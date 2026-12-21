#!/usr/bin/env python3
"""Bounded live Ruxbase CRUD, protected-file and SSE diagnostics; no ranked scores."""
import argparse
from collections import Counter
import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urlencode

import dataset
import seed_ruxbase as seed

COLLECTION = "bench_objects"
PATH = "/api/collections/" + COLLECTION + "/records"
DENIED = (400, 401, 403, 404)


def require(condition, message):
    seed.require(condition, message)


def request(port, method, path, token=None, body=None, content_type=None):
    headers = {"Accept": "*/*"}
    if token:
        headers["Authorization"] = token
    if content_type:
        headers["Content-Type"] = content_type
    started = time.monotonic()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        data = response.read(2 * 1024 * 1024 + 1)
        require(len(data) <= 2 * 1024 * 1024, "oversized response")
        return response.status, data, (time.monotonic() - started) * 1000
    finally:
        conn.close()


def multipart(fields, data, boundary):
    require(bool(re.fullmatch(r"[a-zA-Z0-9]{16,64}", boundary)), "invalid multipart boundary")
    chunks = []
    for k, v in fields.items():
        require(bool(re.fullmatch(r"[a-z_]+", k)) and isinstance(v, str), "invalid multipart field")
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'.encode() + v.encode() + b"\r\n")
    chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="payload"; filename="bench.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + data + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks)


def checked_json(status, raw, message):
    require(status == 200, message + f" (HTTP {status})")
    result = json.loads(raw)
    require(isinstance(result, dict), message)
    return result


def file_schema(tenant_collection, user_collection):
    read = seed.READ_RULE
    owner = read + ' && author_id = @request.auth.id'
    return {"name": COLLECTION, "type": "base", "fields": [
        seed.relation("tenant_id", tenant_collection), seed.relation("author_id", user_collection),
        seed.field("title", required=True),
        seed.field("payload", "file", protected=True, maxSelect=1, maxSize=1048576, required=True)],
        "listRule": read, "viewRule": read,
        "createRule": '@request.auth.id != "" && @request.body.tenant_id = @request.auth.tenant_id && @request.body.author_id = @request.auth.id',
        "updateRule": owner + ' && @request.body.tenant_id:changed = false && @request.body.author_id:changed = false && @request.body.id:changed = false',
        "deleteRule": owner}


def crud_storage(port, client, admin, a, b, collection_id=None):
    status, col = client.request("GET", "/api/collections/" + COLLECTION, admin)
    if collection_id is None:
        require(status == 404, "fresh object collection required")
        tenant_col = seed.ok(client, "GET", "/api/collections/bench_tenants", admin)["id"]
        user_col = seed.ok(client, "GET", "/api/collections/bench_users", admin)["id"]
        spec = file_schema(tenant_col, user_col)
        col = seed.ok(client, "POST", "/api/collections", admin, spec)
    else:
        require(status == 200 and col.get("id") == collection_id, "object collection identity changed")
    require(col.get("name") == COLLECTION and isinstance(col.get("id"),str), "object collection mismatch")
    def empty():
        page=seed.ok(client,"GET",PATH+"?page=1&perPage=1",admin)
        require(page.get("totalItems")==0 and page.get("items")==[],"object collection not empty")
    empty()
    ident = "x" + secrets.token_hex(7)
    foreign_id = "x" + secrets.token_hex(7)
    fields = {"id": ident, "tenant_id": dataset.record_id("t", 0),
              "author_id": dataset.record_id("u", 0), "title": "Synthetic object"}
    data = hashlib.sha256(b"ruxbase-benchmark-storage-v1").digest() * 2048
    digest = hashlib.sha256(data).hexdigest()

    def upload(token, values):
        boundary = secrets.token_hex(16)
        return request(port, "POST", PATH, token, multipart(values, data, boundary),
                       "multipart/form-data; boundary=" + boundary)

    status, _, _ = upload(a, dict(fields, id=foreign_id, tenant_id=dataset.record_id("t", 1)))
    require(status in DENIED, "foreign-tenant create was not denied")
    status, _ = client.request("GET", PATH + "/" + foreign_id, admin)
    require(status == 404, "foreign create persisted")
    status, raw, upload_ms = upload(a, fields)
    row = checked_json(status, raw, "ordinary create/upload failed")
    require(all(row.get(k) == v for k, v in fields.items()), "created object mismatch")
    filename = row.get("payload")
    require(isinstance(filename, str) and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,255}", filename)) and filename not in (".", ".."), "invalid returned file name")
    record_path = PATH + "/" + ident
    require(seed.same_row(seed.ok(client, "GET", record_path, a), dict(fields, payload=filename)), "created object not persisted")
    seed.denied(client, "GET", record_path, b)
    seed.denied(client, "PATCH", record_path, b, {"title": "Forbidden"})
    seed.denied(client, "DELETE", record_path, b)
    require(seed.same_row(seed.ok(client, "GET", record_path, admin), dict(fields, payload=filename)), "denied mutation changed object")
    status, raw, update_ms = request(port, "PATCH", record_path, a,
                                     json.dumps({"title": "Updated object"}).encode(), "application/json")
    updated = checked_json(status, raw, "owner update failed")
    require(updated.get("title") == "Updated object" and seed.ok(client, "GET", record_path, a).get("title") == "Updated object", "owner update not persisted")
    file_path = "/api/files/" + quote(col["id"], safe="") + "/" + ident + "/" + quote(filename, safe="")
    token_a = seed.ok(client, "POST", "/api/files/token", a)["token"]
    token_b = seed.ok(client, "POST", "/api/files/token", b)["token"]
    require(isinstance(token_a, str) and token_a and isinstance(token_b, str) and token_b, "file token missing")
    status, downloaded, download_ms = request(port, "GET", file_path + "?" + urlencode({"token": token_a}))
    require(status == 200 and downloaded == data, "protected file bytes mismatch")
    for suffix in ("", "?" + urlencode({"token": token_b})):
        status, _, _ = request(port, "GET", file_path + suffix)
        require(status in (401,403,404), "protected file leaked")
    status, _, delete_ms = request(port, "DELETE", record_path, a)
    require(status == 204, "owner delete failed")
    status, _ = client.request("GET", record_path, admin)
    require(status == 404, "deleted record remains")
    status, _, _ = request(port, "GET", file_path + "?" + urlencode({"token": token_a}))
    require(status == 404, "deleted file remains accessible")
    empty()
    return {"status":"DIAGNOSTIC_PASS", "collection_id":col["id"],"cleanup":"PASS",
            "created":1,"updated":1,"deleted":1,
            "foreign_create_read_update_delete_denied":4,"file_bytes":len(data),"file_sha256":digest,
            "anonymous_and_foreign_download_denied":2,"download_verified":True,
            "single_operation_ms":{"create_with_upload":upload_ms,"update":update_ms,
                                   "download":download_ms,"delete":delete_ms}}


def read_frame(stream):
    """Parse one bounded SSE event; comments and empty heartbeat frames are ignored."""
    event = None
    data = []
    total = 0
    while True:
        line = stream.readline(65537)
        if not line:
            raise EOFError("SSE ended")
        total += len(line)
        require(len(line) <= 65536 and total <= 131072, "SSE frame too large")
        line = line.rstrip(b"\r\n")
        if not line:
            if data:
                return event or "message", json.loads(b"\n".join(data))
            event, total = None, 0
        elif line.startswith(b"event:"):
            event = line[6:].lstrip(b" ").decode("utf-8")
        elif line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))


class Subscriber:
    def __init__(self, port, client, name, token, events, *, host="127.0.0.1"):
        self.name = name
        self.events = events
        self.stop = threading.Event()
        self.failed = threading.Event()
        self.conn = http.client.HTTPConnection(host, port, timeout=8)
        self.thread = None
        try:
            self.conn.request("GET", "/api/realtime", headers={"Accept":"text/event-stream"})
            self.response = self.conn.getresponse()
            require(self.response.status == 200 and self.response.getheader("Content-Type", "").startswith("text/event-stream"), "SSE connect failed")
            event, data = read_frame(self.response)
            require(event == "PB_CONNECT" and isinstance(data.get("clientId"), str) and data["clientId"], "missing SSE connect acknowledgement")
            status, _ = client.request("POST", "/api/realtime", token, {"clientId": data["clientId"], "subscriptions":["bench_posts/*"]})
            require(status == 204, f"SSE subscription rejected (HTTP {status})")
            self.thread = threading.Thread(target=self.read, daemon=True)
            self.thread.start()
        except BaseException:
            self.conn.close()
            raise

    def read(self):
        try:
            while not self.stop.is_set():
                event, data = read_frame(self.response)
                self.events.put_nowait((self.name, event, data, time.monotonic()))
        except Exception:
            if not self.stop.is_set():
                self.failed.set()

    def close(self):
        self.stop.set()
        if self.conn.sock:
            try:
                self.conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        try:
            if self.thread:
                self.thread.join(2)
                require(not self.thread.is_alive(),"SSE reader did not stop")
        finally:
            self.conn.close()


def reconcile(events, expected, starts):
    seen = Counter()
    latencies = []
    for name,event,body,received in events:
        require(event == "bench_posts/*" and isinstance(body,dict) and body.get("action") == "update", "unexpected SSE event or stream failure")
        row = body.get("record")
        require(isinstance(row,dict), "missing SSE record")
        key = (name,row.get("id"),row.get("title"))
        require(key in expected and seed.same_row(row,expected[key]), "unexpected, foreign or mismatched SSE delivery")
        seen[key] += 1
        require(seen[key] == 1, "duplicate SSE delivery")
        ms = (received - starts[(row["id"],row["title"])])*1000
        require(ms >= 0, "invalid SSE timing")
        latencies.append(ms)
    require(set(seen) == set(expected), "missing SSE deliveries")
    return {"status":"DIAGNOSTIC_PASS","expected_pairs":len(expected),"received_pairs":len(seen),
            "duplicates":0,"unexpected":0,"missing":0,
            "request_start_to_receive_ms":{"min":min(latencies),"max":max(latencies),
                                            "mean":sum(latencies)/len(latencies)}}


def realtime(port,client,a,b,manifest,*,remote_admission=None):
    host="127.0.0.1"
    if remote_admission is not None:
        import remote_transport
        require(isinstance(remote_admission,remote_transport.Admission) and remote_admission.allow_mutations is True
                and remote_admission.args.port==port,"explicit remote mutation admission required")
        remote_admission.validate(remote_admission.origin)
        host=remote_admission.peer
    rows = dataset.rows("posts",manifest["post_count"],manifest["seed"])
    originals = [next(rows),next(rows)]
    tokens = [a,b]
    expected,starts = {},{}
    events = queue.Queue(maxsize=128)
    subscribers=[]
    changed=set()
    try:
        for name,token in (("A1",a),("A2",a),("B1",b)):
            subscribers.append(Subscriber(port,client,name,token,events,**({"host":host} if remote_admission is not None else {})))
        nonce=secrets.token_hex(6)
        for step in range(2):
            for tenant,row in enumerate(originals):
                title=f"SSE diagnostic {nonce} {step} {tenant}"
                changed.add(tenant)
                starts[(row["id"],title)] = time.monotonic()
                path=seed.path_for("posts")+"/"+row["id"]
                updated=dict(row,title=title)
                require(seed.same_row(seed.ok(client,"PATCH",path,tokens[tenant],{"title":title}),updated),"SSE mutation acknowledgement mismatch")
                require(seed.same_row(seed.ok(client,"GET",path,tokens[tenant]),updated),"SSE mutation persistence mismatch")
                for name in (("A1","A2") if tenant==0 else ("B1",)):
                    expected[(name,row["id"],title)]=updated
        collected=[]
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            try:
                collected.append(events.get(timeout=max(0.001,deadline-time.monotonic())))
            except queue.Empty:
                break
        require(not any(sub.failed.is_set() for sub in subscribers),"SSE reader failure")
        result=reconcile(collected,expected,starts)
        result["frames_by_subscriber"]={sub.name:sum(name==sub.name for name,_,_,_ in collected) for sub in subscribers}
        result["subscribers"]=3
        result["acknowledged_mutations"]=4
    finally:
        failures=[]
        for sub in subscribers:
            try:
                sub.close()
            except Exception:
                failures.append("close")
        # Restore known seeded values after closing observation streams.
        for tenant in sorted(changed):
            row=originals[tenant]
            path=seed.path_for("posts")+"/"+row["id"]
            try:
                seed.ok(client,"PATCH",path,tokens[tenant],{"title":row["title"]})
                require(seed.same_row(seed.ok(client,"GET",path,tokens[tenant]),row),"SSE restore failed")
            except Exception:
                failures.append("restore")
        require(not failures,"SSE close or restore failed")
    result["restored_posts"]=len(changed)
    return result



def provision_native_memberships(deployment,lock_path=None):
    """Provision only the two synthetic IAM memberships on the receipt-bound CI DB.

    Schema mirrors pinned core/principal.go EnsureIAMSystemTables. No change
    to serving rules, role grants, RLS, or engine source.
    """
    seed.deployment_origin(deployment,lock_path)
    project=json.loads((Path(deployment)/"receipt.json").read_text())["project"]
    ids=subprocess.run(["docker","--host","unix:///var/run/docker.sock","ps","--filter",
                        "label=com.docker.compose.project="+project,"--filter",
                        "label=com.docker.compose.service=postgres","--format","{{.ID}}"],
                       capture_output=True,text=True,check=True,timeout=10).stdout.splitlines()
    require(len(ids)==1 and re.fullmatch(r"[a-f0-9]{12,64}",ids[0]),"native IAM database identity mismatch")
    sql="""\n\\set VERBOSITY sqlstate\n\\echo IAM_SCHEMA\nBEGIN;
SET LOCAL statement_timeout='5s';
CREATE TABLE IF NOT EXISTS _tenants (
 id VARCHAR(15) PRIMARY KEY, name VARCHAR(255) NOT NULL, slug VARCHAR(255) NOT NULL UNIQUE,
 status VARCHAR(32) NOT NULL DEFAULT 'active', created TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 updated TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE INDEX IF NOT EXISTS idx__tenants_status ON _tenants(status);
CREATE INDEX IF NOT EXISTS idx__tenants_slug ON _tenants(slug);
CREATE TABLE IF NOT EXISTS _tenant_memberships (
 id VARCHAR(15) PRIMARY KEY, tenant_id VARCHAR(15) NOT NULL REFERENCES _tenants(id) ON DELETE CASCADE,
 user_id VARCHAR(15) NOT NULL, role VARCHAR(64) NOT NULL DEFAULT 'member',
 status VARCHAR(32) NOT NULL DEFAULT 'active', created TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 updated TIMESTAMPTZ NOT NULL DEFAULT NOW(), CONSTRAINT uq_tenant_user UNIQUE(tenant_id,user_id));
CREATE INDEX IF NOT EXISTS idx__tenant_memberships_user ON _tenant_memberships(user_id);
CREATE INDEX IF NOT EXISTS idx__tenant_memberships_tenant ON _tenant_memberships(tenant_id);
CREATE INDEX IF NOT EXISTS idx__tenant_memberships_status ON _tenant_memberships(status);
\\echo IAM_CANONICAL_USERS
DO $bench$ BEGIN
 IF (SELECT count(*) FROM bench_users WHERE (id='u00000000000000' AND tenant_id='t00000000000000') OR (id='u00000000000002' AND tenant_id='t00000000000001'))<>2
 THEN RAISE EXCEPTION 'canonical users missing'; END IF;
END $bench$;
\\echo IAM_TENANT_INSERT
INSERT INTO _tenants(id,name,slug,status) VALUES
 ('t00000000000000','Benchmark tenant A','bench-native-a','active'),
 ('t00000000000001','Benchmark tenant B','bench-native-b','active');
\\echo IAM_MEMBERSHIP_INSERT
INSERT INTO _tenant_memberships(id,tenant_id,user_id,role,status) VALUES
 ('m00000000000000','t00000000000000','u00000000000000','member','active'),
 ('m00000000000001','t00000000000001','u00000000000002','member','active');
COMMIT;
"""
    # No upsert or overwrite. Password stays inside the disposable container.
    p=subprocess.run(["docker","--host","unix:///var/run/docker.sock","exec","-i",ids[0],
                      "psql","-X","-q","-v","ON_ERROR_STOP=1","-U","bench_owner","-d","ruxbase"],
                     input=sql,text=True,capture_output=True,timeout=15,check=False)
    if p.returncode!=0:
        markers=[line for line in p.stdout.splitlines() if line in ("IAM_SCHEMA","IAM_CANONICAL_USERS","IAM_TENANT_INSERT","IAM_MEMBERSHIP_INSERT")]
        codes=re.findall(r"\b[0-9A-Z]{5}\b",p.stderr)
        raise seed.SeedError("native IAM fixture transaction failed at "+(markers[-1] if markers else "PSQL_START")+" SQLSTATE="+(codes[-1] if codes else "UNKNOWN"))
    return {"tenants":2,"ordinary_memberships":2,"mode":"disposable_sql_fixture"}


def run(deployment,seed_dir,out,confirmed,lock_path=None):
    require(confirmed,"disposable confirmation required")
    port=seed.deployment_origin(deployment,lock_path)
    folder=Path(seed_dir)
    previous=json.loads((folder/"receipt.json").read_text())
    require(previous.get("status")=="DIAGNOSTIC_PASS" and previous.get("platform")=="ruxbase" and previous.get("ranked_ready") is False,"successful diagnostic seed required")
    credentials=json.loads((folder/"users.local.json").read_text())
    result={"kind":"LIVE_RUXBASE_FEATURE_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,
            "strict_rls_verified":False,"fixture":previous["fixture"]}
    with os.fdopen(os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
        json.dump(result,f)
    try:
        import platform_envelope
        if platform_envelope.enabled():
            import aligned_native
            aligned_native.bind(json.loads((Path(deployment)/"resource-before.json").read_text()),folder.parent/"feature-resources")
        client=seed.Client(port,70)
        admin=seed.auth(client,"_superusers",os.environ["BENCH_ADMIN_EMAIL"],os.environ["BENCH_ADMIN_PASSWORD"])
        tokens=[]
        for i in (0,2):
            uid=dataset.record_id("u",i)
            entry=credentials[uid]
            tokens.append(seed.auth(client,"bench_users",entry["email"],entry["password"],uid))
        if os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted":
            import query_pages
            result["pagination"]={}
            query_pages.run("ruxbase",f"http://127.0.0.1:{port}",previous["fixture"],tokens,result["pagination"])
            import query_relations
            result["relations"]={}
            query_relations.run("ruxbase",f"http://127.0.0.1:{port}",previous["fixture"],tokens,result["relations"])
            import crud_records
            crud_client=seed.Client(port,190)
            peer_entry=credentials[dataset.record_id("u",1)]
            peer_token=seed.auth(crud_client,"bench_users",peer_entry["email"],peer_entry["password"],dataset.record_id("u",1))
            require(crud_client.request("GET","/api/collections/bench_crud",admin)[0]==404,"fresh CRUD collection required")
            tenant_col=seed.ok(crud_client,"GET","/api/collections/bench_tenants",admin)["id"]
            user_col=seed.ok(crud_client,"GET","/api/collections/bench_users",admin)["id"]
            col=seed.ok(crud_client,"POST","/api/collections",admin,crud_records.ruxbase_schema(tenant_col,user_col))
            require(col.get("name")==crud_records.TABLE,"CRUD collection mismatch")
            def scan_crud():
                page=seed.ok(crud_client,"GET",crud_records.base_path("ruxbase")+"?page=1&perPage=100",admin)
                require(isinstance(page.get("items"),list) and page.get("totalItems")==len(page["items"]),"CRUD scan truncated")
                return page["items"]
            result["create_read_delete"]={}
            crud_records.run("ruxbase",f"http://127.0.0.1:{port}",[tokens[0],peer_token,tokens[1]],scan_crud,result["create_read_delete"])
            import mutation_repeat
            result["repeated_crud"]={}
            mutation_repeat.repeat_crud("ruxbase",f"http://127.0.0.1:{port}",[tokens[0],peer_token,tokens[1]],scan_crud,result["repeated_crud"])
            result["serial_mixed"]={}
            mutation_repeat.mixed("ruxbase",f"http://127.0.0.1:{port}",previous["fixture"],[tokens[0],peer_token,tokens[1]],result["serial_mixed"])
            client=seed.Client(port,70)
            result["serial_mixed"]["independently_verified_posts"]=seed.verify_table(client,"posts",previous["fixture"],admin)
        if os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted":
            import storage_repeat
            result["repeated_storage"]={}
            collection_id=None
            def storage_round(receipt,deadline):
                nonlocal collection_id
                receipt.update(crud_storage(port,seed.Client(port,min(60,deadline-time.monotonic())),admin,*tokens,
                                            collection_id=collection_id))
                collection_id=receipt["collection_id"]
            storage_repeat.run("ruxbase",storage_round,result["repeated_storage"])
            result["crud_storage"]=result["repeated_storage"]["rounds"][0]["receipt"]
        else:
            result["crud_storage"]=crud_storage(port,client,admin,*tokens)
        result["native_iam"]=provision_native_memberships(deployment,lock_path)
        if os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted":
            import realtime_repeat
            result["repeated_realtime"]={}
            def realtime_round(receipt,deadline):
                remaining=deadline-time.monotonic()
                require(remaining>=30,"insufficient Realtime budget")
                receipt.update(realtime(port,seed.Client(port,min(remaining,70)),*tokens,previous["fixture"]))
            realtime_repeat.run("ruxbase",realtime_round,result["repeated_realtime"])
            result["realtime"]=result["repeated_realtime"]["rounds"][0]["receipt"]
            result["repeated_realtime"]["independently_verified_posts"]=seed.verify_table(seed.Client(port,70),"posts",previous["fixture"],admin)
        else:
            result["realtime"]=realtime(port,client,*tokens,previous["fixture"])
        if os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted":
            import runtime_inventory
            deployment_receipt=json.loads((Path(deployment)/"receipt.json").read_text())
            model=json.loads((Path(deployment)/"compose.json").read_text())
            result["runtime_observation"]={}
            runtime_inventory.observe_ci("ruxbase",deployment_receipt["project"],deployment_receipt["origin"],
                                         model["services"],Path(out).parent/"ruxbase-runtime",result["runtime_observation"])
            if os.environ.get("BENCH_VERIFY_REGISTRY")=="true":
                import build_provenance
                result["local_build_provenance"]=build_provenance.running(deployment,result["runtime_observation"])
                first=json.loads((Path(deployment)/"running-build-before.json").read_text())
                seed.require(first.get("status")=="RUNNING_BUILD_BOUND_REVIEW_REQUIRED","missing pre-workload build binding")
                build_provenance.check_generation(first,result["local_build_provenance"])
                result["local_build_provenance"]["pre_post_generation_match"]=True
            import platform_envelope
            if platform_envelope.enabled():
                first=json.loads((Path(deployment)/"resource-before.json").read_text())
                platform_envelope.check_continuity(first,result["runtime_observation"]["shared_envelope"])
                result["shared_envelope_pre_post_match"]=True
        result["status"]="DIAGNOSTIC_PASS"
    except seed.SeedError as exc:
        result["failure_reason"]=str(exc)
        raise
    except Exception as exc:
        result["failure_reason"]=type(exc).__name__
        raise
    finally:
        Path(out).write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--deployment",required=True)
    p.add_argument("--seed",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--confirm-disposable",action="store_true")
    p.add_argument("--source-lock",help="selected source lock; default is the canonical lock")
    a=p.parse_args()
    try:
        result=run(a.deployment,a.seed,a.out,a.confirm_disposable,a.source_lock)
        print(json.dumps({k:v for k,v in result.items() if k!="fixture"},indent=2))
        return 0
    except (seed.SeedError,ValueError,OSError,KeyError,TypeError,AttributeError,EOFError,http.client.HTTPException,subprocess.SubprocessError):
        print("Live feature diagnostic failed; inspect sanitized receipt. No secrets emitted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
