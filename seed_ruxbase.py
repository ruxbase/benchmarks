#!/usr/bin/env python3
"""Seed and verify a fresh, local Ruxbase diagnostic stack. Never ranked evidence."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import urlencode, urlsplit

import dataset
from sources import load_lock

NAMES = {t: "bench_" + t for t in dataset.TABLES}
BATCH = 25
PAGE = 200
READ_RULE = '@request.auth.id != "" && tenant_id = @request.auth.tenant_id'
UPDATE_RULE = (READ_RULE + ' && author_id = @request.auth.id'
               + ' && @request.body.tenant_id:changed = false'
               + ' && @request.body.author_id:changed = false'
               + ' && @request.body.category_id:changed = false'
               + ' && @request.body.id:changed = false')


class SeedError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise SeedError(message)


def deployment_origin(directory, lock_path=None):
    """Bind the target to the prepared project on the local Linux Docker daemon."""
    directory = Path(directory).resolve(strict=True)
    receipt = json.loads((directory / "receipt.json").read_text())
    compose = directory / "compose.json"
    pin = load_lock(lock_path)["platforms"]["ruxbase"]
    require(receipt.get("status") == "PREPARED_NOT_STARTED"
            and receipt.get("purpose") == "LOCAL_DIAGNOSTIC_ONLY"
            and receipt.get("platform") == "ruxbase"
            and receipt.get("ranked_ready") is False
            and receipt.get("source_commit") == pin["commit"]
            and receipt.get("source_tree") == pin["tree"]
            and receipt.get("compose_sha256") == hashlib.sha256(compose.read_bytes()).hexdigest(),
            "deployment receipt or source identity mismatch")
    project = receipt["project"]
    require(isinstance(project, str) and re.fullmatch(r"rbbench-[a-f0-9]{12}", project), "invalid project")
    origin = urlsplit(receipt["origin"])
    require(origin.scheme == "http" and origin.hostname == "127.0.0.1"
            and origin.username is None and origin.password is None
            and origin.path == "" and not origin.query and not origin.fragment
            and origin.port is not None and 1024 <= origin.port <= 65535
            and receipt["origin"] == f"http://127.0.0.1:{origin.port}", "non-local origin")
    model = json.loads(compose.read_text())
    require(model.get("name") == project and set(model["services"]) == {"postgres", "app"},
            "unexpected diagnostic topology")
    expected_port = [{"target": 8090, "published": str(origin.port), "host_ip": "127.0.0.1", "protocol": "tcp"}]
    require(model["services"]["app"].get("ports") == expected_port
            and not model["services"]["postgres"].get("ports"), "unexpected port bindings")

    def docker(*args):
        return subprocess.run(["docker", "--host", "unix:///var/run/docker.sock", *args],
                              check=True, capture_output=True, text=True, timeout=10).stdout.strip()

    for service in ("app", "postgres"):
        ids = docker("ps", "--filter", f"label=com.docker.compose.project={project}",
                     "--filter", f"label=com.docker.compose.service={service}", "--format", "{{.ID}}").splitlines()
        require(len(ids) == 1 and re.fullmatch(r"[a-f0-9]{12,64}", ids[0]), "expected one running service")
        # Return only port mappings, not container environment or secret material.
        ports = json.loads(docker("inspect", "--format", "{{json .NetworkSettings.Ports}}", ids[0]))
        bound = {k: v for k, v in (ports or {}).items() if v}
        wanted = {"8090/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(origin.port)}]} if service == "app" else {}
        require(bound == wanted, "unexpected runtime port bindings")
    return origin.port


class Client:
    def __init__(self, port, seconds, host="127.0.0.1"):
        self.port = port
        self.host = host
        self.deadline = time.monotonic() + seconds
        self.calls = 0

    def request(self, method, path, token=None, body=None):
        remaining = self.deadline - time.monotonic()
        require(remaining > 0, "setup deadline exceeded")
        require(path.startswith("/api/") and not path.startswith("//"), "invalid API path")
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = token
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, separators=(",", ":")).encode()
        conn = http.client.HTTPConnection(self.host, self.port, timeout=min(30, remaining))
        self.calls += 1
        try:
            conn.request(method, path, body=data, headers=headers)
            response = conn.getresponse()
            raw = response.read(2 * 1024 * 1024 + 1)
            require(len(raw) <= 2 * 1024 * 1024, "response too large")
            require(time.monotonic() <= self.deadline, "setup deadline exceeded")
            # Never follow redirects and never print a response body.
            return response.status, json.loads(raw) if raw and response.status == 200 else None
        finally:
            conn.close()


def ok(client, method, path, token=None, body=None):
    status, result = client.request(method, path, token, body)
    require(status == 200, f"{method} request failed (HTTP {status})")
    return result


def auth(client, collection, email, password, expected_id=None):
    result = ok(client, "POST", f"/api/collections/{collection}/auth-with-password",
                body={"identity": email, "password": password})
    token = result.get("token")
    record = result.get("record", {})
    require(isinstance(token, str) and token and "\r" not in token and "\n" not in token,
            "invalid authentication response")
    if expected_id is not None:
        require(record.get("id") == expected_id and record.get("collectionName") == collection,
                "ordinary user identity mismatch")
    return token


def field(name, kind="text", **options):
    return {"name": name, "type": kind, **options}


def relation(name, collection_id):
    return field(name, "relation", collectionId=collection_id, maxSelect=1, required=True)


def schema(table, ids):
    def rel(name, target):
        return relation(name, ids[target])
    if table == "tenants":
        fields = [field("name", required=True)]
        read = '@request.auth.id != "" && id = @request.auth.tenant_id'
    elif table == "users":
        fields = [field("username", required=True), rel("tenant_id", "tenants")]
        read = '@request.auth.id != "" && id = @request.auth.id'
    elif table == "categories":
        fields = [rel("tenant_id", "tenants"), field("name", required=True)]
        read = READ_RULE
    elif table == "posts":
        fields = [rel("tenant_id", "tenants"), rel("author_id", "users"),
                  rel("category_id", "categories"), field("title", required=True),
                  field("body", required=True), field("n", "number", onlyInt=True),
                  field("published", "bool")]
        read = READ_RULE
    elif table == "comments":
        fields = [rel("tenant_id", "tenants"), rel("post_id", "posts"),
                  rel("author_id", "users"), field("body", required=True)]
        read = READ_RULE
    else:
        raise SeedError("unknown table")
    spec = {"name": NAMES[table], "type": "auth" if table == "users" else "base",
            "fields": fields, "listRule": read, "viewRule": read,
            "createRule": None, "deleteRule": None,
            "updateRule": UPDATE_RULE if table == "posts" else None}
    if table == "users":
        spec["passwordAuth"] = {"enabled": True, "identityFields": ["email"]}
    if table == "posts":
        spec["indexes"] = ["CREATE INDEX idx_bench_posts_tenant_n ON bench_posts (tenant_id, n)"]
    return spec


def path_for(table):
    return f"/api/collections/{NAMES[table]}/records"


def expected_rows(table, manifest):
    return dataset.rows(table, manifest["post_count"], manifest["seed"])


def same_row(actual, expected):
    return isinstance(actual, dict) and all(k in actual and type(actual[k]) is type(v) and actual[k] == v
                                            for k, v in expected.items())


def verify_table(client, table, manifest, token, *, evidence=None):
    iterator = iter(expected_rows(table, manifest))
    hasher = hashlib.sha256()
    count = 0
    page = 1
    expected_count = manifest["tables"][table]["rows"]
    while True:
        query = urlencode({"page": page, "perPage": PAGE, "sort": "id"})
        result = ok(client, "GET", path_for(table) + "?" + query, token)
        require(result.get("totalItems") == expected_count, f"{table}: persisted count mismatch")
        items = result.get("items")
        require(isinstance(items, list) and len(items) <= PAGE, f"{table}: invalid list response")
        for item in items:
            expected = next(iterator, None)
            require(expected is not None and same_row(item, expected), f"{table}: persisted row mismatch")
            if evidence is not None:
                hasher.update(dataset.encoded({k:item[k] for k in expected}))
            count += 1
        if count >= expected_count:
            break
        require(len(items) == PAGE, f"{table}: truncated list")
        page += 1
    require(next(iterator, None) is None and count == expected_count, f"{table}: missing rows")
    if evidence is not None:
        digest={"rows":count,"sha256":hasher.hexdigest()}
        require(digest==manifest["tables"][table],f"{table}: persisted digest mismatch")
        evidence[table]=digest
    return count


def denied(client, method, path, token=None, body=None):
    status, _ = client.request(method, path, token, body)
    require(status in (401, 403, 404), f"expected authorization denial, got HTTP {status}")


def _login_record(client, email, password):
    """Record for a successful bench_users login, or None when the server refuses the credential."""
    status, result = client.request("POST", "/api/collections/bench_users/auth-with-password", None,
                                    {"identity": email, "password": password})
    return result.get("record") if status == 200 else None


# Canonical medium setup budget (receipt-recorded). Longer budgets are an explicit, bounded option
# for authorized local diagnostics only.
MEDIUM_SETUP_SECONDS = 2700
MEDIUM_SETUP_MAX_SECONDS = 10800


def medium_setup_budget(requested, hosted):
    if requested is None:
        return MEDIUM_SETUP_SECONDS
    require(MEDIUM_SETUP_SECONDS <= requested <= MEDIUM_SETUP_MAX_SECONDS,"medium setup budget out of bounds")
    require(requested == MEDIUM_SETUP_SECONDS or not hosted,
            "extended medium setup budget is for authorized local diagnostics only")
    return requested


def probe(client, manifest, passwords, admin):
    u0 = dataset.record_id("u", 0)
    u1 = dataset.record_id("u", 2)
    a = auth(client, NAMES["users"], "bench000@example.invalid", passwords[u0], u0)
    b = auth(client, NAMES["users"], "bench002@example.invalid", passwords[u1], u1)
    posts = expected_rows("posts", manifest)
    own, other = next(posts), next(posts)
    own_path, other_path = path_for("posts") + "/" + own["id"], path_for("posts") + "/" + other["id"]
    require(same_row(ok(client, "GET", own_path, a), own), "own read mismatch")
    require(same_row(ok(client, "GET", other_path, b), other), "second tenant read mismatch")
    denied(client, "GET", other_path, a)
    denied(client, "GET", own_path, b)
    denied(client, "GET", own_path)
    # Unfiltered list must contain only the caller's tenant, with the expected count.
    expected_count = manifest["post_count"] // dataset.TENANTS
    for token, tenant in ((a, own["tenant_id"]), (b, other["tenant_id"])):
        data = ok(client, "GET", path_for("posts") + "?page=1&perPage=20&sort=id", token)
        items = data.get("items")
        require(data.get("totalItems") == expected_count and isinstance(items, list)
                and len(items) == min(20, expected_count)
                and all(i.get("tenant_id") == tenant for i in items), "tenant list mismatch")
    anonymous = ok(client, "GET", path_for("posts") + "?perPage=20", None)
    require(anonymous.get("totalItems") == 0 and anonymous.get("items") == [], "anonymous list leaked")
    denied(client, "PATCH", other_path, a, {"title": "denied probe"})
    denied(client, "PATCH", own_path, a, {"tenant_id": other["tenant_id"]})
    # Verify denied changes really did not persist.
    require(same_row(ok(client, "GET", own_path, admin), own), "denied tenant reassignment changed data")
    require(same_row(ok(client, "GET", other_path, admin), other), "denied cross-tenant update changed data")
    change = {"title": "Authorized diagnostic update"}
    require(ok(client, "PATCH", own_path, a, change).get("title") == change["title"], "own update failed")
    require(ok(client, "GET", own_path, admin).get("title") == change["title"], "own update not persisted")
    ok(client, "PATCH", own_path, a, {"title": own["title"]})
    require(same_row(ok(client, "GET", own_path, admin), own), "restore mismatch")
    return {"ordinary_login": 2, "own_read": 2, "cross_tenant_read_denied": 2,
            "anonymous_read_denied": 1, "tenant_lists_verified": 2,
            "anonymous_list_empty": 1, "forbidden_updates_denied_and_verified": 2,
            "own_update_persisted_and_restored": 1}


def seed(client, manifest, admin_email, admin_password, out, *, medium_seed_only=False, project=None, auth_check=False,
         setup_budget_seconds=MEDIUM_SETUP_SECONDS):
    if medium_seed_only:
        import live_fixture_scan,fixture_admission,auth_associations
        live_fixture_scan.guard_medium(os.environ.get('BENCH_SHARED_ENVELOPE')=='true', project=project)
        fixture_admission.scope(manifest)
    admin = auth(client, "_superusers", admin_email, admin_password)
    # Never delete or replace existing collections, or modify server settings.
    for name in NAMES.values():
        status, _ = client.request("GET", "/api/collections/" + name, admin)
        require(status == 404, "fresh benchmark collections required")
    batch = ok(client, "GET", "/api/settings", admin).get("batch", {})
    require(batch.get("enabled") is True and batch.get("maxRequests", 0) >= BATCH
            and batch.get("timeout", 0) >= 20, "enable diagnostic batch settings before seeding")
    out = Path(out)
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    passwords = {r["id"]: secrets.token_urlsafe(24) for r in expected_rows("users", manifest)}
    credentials = {r["id"]: {"email": r["email"], "password": passwords[r["id"]]}
                   for r in expected_rows("users", manifest)}
    with os.fdopen(os.open(out / "users.local.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fp:
        json.dump(credentials, fp)
    receipt = {"status": "INCOMPLETE", "platform": "ruxbase", "kind": "DIAGNOSTIC_ONLY",
               "ranked_ready": False, "strict_rls_verified": False,
               "verified_rows": {}, "probes": {}, "fixture": manifest}
    if medium_seed_only:
        receipt.update(kind="RUXBASE_MEDIUM_NATIVE_SEED",timed_workloads="NOT_RUN",persisted_before={},persisted_after={},
                       acknowledged_rows={},setup_budget_seconds=setup_budget_seconds)
    def save():
        (out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    save()
    try:
        ids = {}
        for table in dataset.TABLES:
            if medium_seed_only:
                receipt["stage"]=f"create {table}"
                receipt["acknowledged_rows"][table]=0
            created = ok(client, "POST", "/api/collections", admin, schema(table, ids))
            require(created.get("name") == NAMES[table] and isinstance(created.get("id"), str)
                    and created["id"], "collection identity mismatch")
            ids[table] = created["id"]
            pending = []
            def flush():
                if not pending:
                    return
                result = ok(client, "POST", "/api/batch", admin, {"requests": pending})
                require(isinstance(result, list) and len(result) == len(pending), "batch count mismatch")
                for item, request in zip(result, pending):
                    require(item.get("status") == 200 and item.get("body", {}).get("id") == request["body"]["id"],
                            "batch record identity mismatch")
                if medium_seed_only:
                    receipt["acknowledged_rows"][table]+=len(pending)
                pending.clear()
            if medium_seed_only: receipt["stage"]=f"batch import {table}"
            for row in expected_rows(table, manifest):
                body = dict(row)
                if table == "users":
                    body.update(password=passwords[row["id"]], passwordConfirm=passwords[row["id"]], verified=True)
                pending.append({"method": "POST", "url": path_for(table), "body": body})
                if len(pending) == BATCH:
                    flush()
            flush()
            if medium_seed_only: receipt["stage"]=f"scan before {table}"
            receipt["verified_rows"][table] = verify_table(client, table, manifest, admin,
                evidence=receipt.get("persisted_before"))
            save()
        if medium_seed_only: receipt["stage"]="ordinary authorization probes"
        receipt["probes"] = probe(client, manifest, passwords, admin)
        if medium_seed_only:
            for table in dataset.TABLES:
                receipt["stage"]=f"scan after {table}"
                verify_table(client,table,manifest,admin,evidence=receipt["persisted_after"])
            require(receipt["persisted_before"]==receipt["persisted_after"]==manifest["tables"],"medium fixture digest mismatch")
            receipt["native_fixture_content_verified"]=True
            if auth_check:
                receipt["stage"]="persisted authentication associations"
                receipt["auth_associations"]=auth_associations.verify(
                    list(expected_rows("users",manifest)),credentials,
                    lambda email,password: _login_record(client,email,password))
        receipt["status"] = "DIAGNOSTIC_PASS"
        if medium_seed_only: receipt["stage"]="complete"
    except (SeedError,OSError,ValueError,KeyError,TypeError,http.client.HTTPException) as exc:
        if medium_seed_only: receipt["failure_class"]=type(exc).__name__
        raise
    finally:
        receipt["http_calls"] = client.calls
        save()
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployment", required=True)
    parser.add_argument("--source-lock", help="selected source lock; default is the canonical lock")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--out", required=True, help="new private directory outside source and benchmark checkouts")
    parser.add_argument("--setup-seconds", type=int, default=300, choices=range(30, 601), metavar="30..600")
    parser.add_argument("--confirm-disposable", action="store_true")
    args = parser.parse_args()
    try:
        require(args.confirm_disposable, "disposable confirmation required")
        port = deployment_origin(args.deployment, args.source_lock)
        manifest = dataset.verify(args.dataset)
        require(manifest["profile"] in ("small", "medium"), "only small/medium diagnostic seeding supported")
        email, password = os.environ.get("BENCH_ADMIN_EMAIL"), os.environ.get("BENCH_ADMIN_PASSWORD")
        require(email and password, "set admin credentials in environment")
        result = seed(Client(port, args.setup_seconds), manifest, email, password, args.out)
        print(json.dumps({k: v for k, v in result.items() if k != "fixture"}, indent=2))
        return 0
    except SeedError as exc:
        print(f"Diagnostic seeding failed: {exc}", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException, subprocess.SubprocessError) as exc:
        print(f"Diagnostic seeding failed: {type(exc).__name__}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
