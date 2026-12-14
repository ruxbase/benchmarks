"""Actual pinned TrailBase binary diagnostic, fresh local depot only."""
import argparse
from contextlib import nullcontext
import http.client
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dataset
import live_fixture_scan
import fixture_admission
import competitor_fixtures as fixtures
import read_bench
import auth_probe
import trailbase_realtime
import trailbase_storage
import crud_records
import auth_load
import live_mixed
import native_runtime
import native_envelope
import platform_envelope

PORT=18400


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def command(binary,depot,*args,timeout=120):
    p=subprocess.run([str(binary),"--depot",str(depot),*args],
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=timeout,check=False)
    require(p.returncode==0,"TrailBase CLI command failed: "+args[0])


def request(method,path,token=None,body=None):
    headers={"Content-Type":"application/json","Accept":"application/json"}
    if token:
        headers["Authorization"]="Bearer "+token
    conn=http.client.HTTPConnection("127.0.0.1",PORT,timeout=5)
    try:
        conn.request(method,path,body=json.dumps(body).encode() if body is not None else None,headers=headers)
        response=conn.getresponse()
        raw=response.read(2*1024*1024+1)
        require(len(raw)<=2*1024*1024,"oversized response")
        return response.status,json.loads(raw) if raw and response.status==200 and method!="POST_LOGOUT" else None
    finally:
        conn.close()


def normalize(row):
    require(isinstance(row,dict) and row.get("published") in (0,1,False,True),"invalid record")
    return {k:(row["logical_id"] if k=="id" else bool(row[k]) if k=="published" else row[k]) for k in read_bench.FIELDS}


def run(binary,out,archive,medium_seed_only=False):
    out=Path(out).resolve()
    out.mkdir(mode=0o700,exist_ok=False)
    depot=out/"depot"
    result={"kind":"LIVE_TRAILBASE_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,"release":"v0.37.5"}
    stage="initialize"
    server=None
    shared=False
    migration=None
    storage_migration=None
    log_handle=None
    try:
        shared=platform_envelope.enabled()
        if medium_seed_only:
            live_fixture_scan.guard_medium(shared)
            result.update(kind="TRAILBASE_MEDIUM_NATIVE_SEED",timed_workloads="NOT_RUN",fixture_profile="medium")
        # Same CI-only canonical 4000-post fixture as Ruxbase and Supabase.
        with (nullcontext() if medium_seed_only else patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":live_mixed.POSTS}})):
            manifest=dataset.generate(out/"fixture","medium" if medium_seed_only else "small",42)
        if medium_seed_only: fixture_admission.scope(manifest)
        result["fixture"]=manifest
        users=fixtures.canonical_users(manifest)
        mapping={u["id"]:uuid.uuid4().hex for u in users}
        passwords={u["id"]:secrets.token_urlsafe(24) for u in users}
        with fixtures.private_file(out/"map.json") as f:
            json.dump(mapping,f)
        with (nullcontext() if medium_seed_only else patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":live_mixed.POSTS}})):
            fixtures.export("trailbase",out/"fixture",out/"map.json",out/"export",True)
        command(binary,depot,"migration","apply",timeout=60)
        stage="create verified native users"
        # Pinned upstream test fixture uses hash_password() in a migration.
        # The current schema stores a verified address in email, not a verified flag.
        migration=depot/"migrations/main/U1799999999__benchmark_users.sql"
        with fixtures.private_file(migration) as f:
            for u in users:
                values=[bytes.fromhex(mapping[u["id"]]),u["email"],u["username"]]
                f.write("INSERT INTO _user(id,email,username,password_hash,admin) VALUES ("+
                        ",".join(fixtures.sql_value(v) for v in values)+
                        ",hash_password("+fixtures.sql_value(passwords[u["id"]])+"),0);\n")
        command(binary,depot,"migration","apply",timeout=150)
        # Preserve the applied migration until the server has stopped: the pinned
        # migration runner validates migration history during startup.
        # This file is mode 0600 in the ephemeral private depot.
        stage="load and verify fixture"
        dbpath=depot/"data/main.db"
        require(dbpath.is_file(),"native database missing")
        db=sqlite3.connect(dbpath)
        try:
            db.executescript((out/"export/seed.sql").read_text())
            db.row_factory=sqlite3.Row
            counts={}
            for table in dataset.TABLES:
                rows=db.execute("SELECT * FROM bench_"+table+" ORDER BY id")
                n=0
                for i,want in enumerate(dataset.rows(table,manifest["post_count"],manifest["seed"]),1):
                    got=rows.fetchone()
                    require(got is not None and got["id"]==i and got["logical_id"]==want["id"],"persisted identity mismatch")
                    require(all(got[k]==v for k,v in want.items() if k!="id"),"persisted field mismatch")
                    n+=1
                require(rows.fetchone() is None,"extra persisted records")
                counts[table]=n
            result["verified_rows"]=counts
        finally:
            db.close()
        if medium_seed_only:
            result["persisted_before"]=live_fixture_scan.sqlite_scan(dbpath,manifest,mapping)
        stage="initialize native file table"
        storage_migration=depot/"migrations/main/U1800000000__benchmark_files.sql"
        with fixtures.private_file(storage_migration) as f:
            f.write(trailbase_storage.SCHEMA+"\n"+crud_records.SQLITE_SCHEMA)
        command(binary,depot,"migration","apply",timeout=60)
        stage="configure and start actual API"
        config='email {}\nserver { application_name: "Benchmark" site_url: "http://127.0.0.1:18400" }\nauth { user_identifier: REQUIRE_EMAIL }\njobs {}\n'
        # Use the upstream list representation; no public ACL.
        entries=[]
        for table in dataset.TABLES:
            if table=="users":
                continue
            pred,update=fixtures.trailbase_rules(table)
            entry='{ name: "bench_'+table+'" table_name: "bench_'+table+'" acl_authenticated: '+('[READ, UPDATE]' if update else '[READ]')+' read_access_rule: '+json.dumps(pred)
            if update:
                entry+=' update_access_rule: '+json.dumps(update)+' enable_subscriptions: true'
            entries.append(entry+' }')
        entries.append(trailbase_storage.config_entry())
        entries.append(crud_records.trailbase_config())
        (depot/"config.textproto").write_text(config+"record_apis: ["+",\n".join(entries)+"]\n")
        log_handle=fixtures.private_file(out/"server.private.log")
        args=[str(binary),"--depot",str(depot),"run","--address","127.0.0.1:"+str(PORT)]
        server=(native_envelope.HostedServer(args,log_handle) if shared else
                subprocess.Popen(args,stdout=log_handle,stderr=log_handle))
        for _ in range(40):
            require(server.poll() is None,"TrailBase process exited during startup")
            try:
                conn=http.client.HTTPConnection("127.0.0.1",PORT,timeout=1)
                conn.request("GET","/api/records/v1/bench_posts/1")
                conn.getresponse().read()
                conn.close()
                break
            except OSError:
                time.sleep(0.25)
        else:
            raise ValueError("TrailBase API not ready")
        stage="native runtime identity"
        result["native_runtime"]={}
        native_runtime.capture(server.pid,binary,archive,PORT,result["native_runtime"],confirmed=True)
        require(result["native_runtime"]["status"]=="REVIEW_REQUIRED" and result["native_runtime"].get("archive_binary_match") is True
                and result["native_runtime"].get("stable_snapshot") is True,"native runtime identity incomplete")
        if shared:
            stage="native shared envelope before workload"
            result["shared_envelope_before"]=native_envelope.capture(server.pid,result["native_runtime"])
            import aligned_native
            aligned_native.bind(result["shared_envelope_before"],out/"workflow-resources")
        stage="ordinary-user login and access probes"
        tokens=[]
        for i in (0,2):
            u=users[i]
            status,body=request("POST","/api/auth/v1/login",body={"email":u["email"],"password":passwords[u["id"]]})
            require(status==200 and isinstance(body,dict) and isinstance(body.get("auth_token"),str) and body["auth_token"],"native password login failed")
            tokens.append(body["auth_token"])
        rows=list(dataset.rows("posts",manifest["post_count"],manifest["seed"]))
        positive=negative=queries=0
        for tenant,token in enumerate(tokens):
            own=[r for r in rows if r["tenant_id"]==dataset.record_id("t",tenant)]
            for r in own[:2]:
                status,body=request("GET",read_bench.record_path("trailbase",r),token)
                require(status==200 and normalize(body)==r,"point-read mismatch")
                positive+=1
            foreign=rows[1-tenant]
            status,_=request("GET",read_bench.record_path("trailbase",foreign),token)
            require(status in (401,403,404),"foreign read not denied")
            negative+=1
            for threshold in (0,250000,500000,750000):
                expected=sorted((r for r in own if r["n"]>=threshold),key=lambda r:(r["n"],r["id"]))[:10]
                status,body=request("GET",read_bench.query_path("trailbase",threshold,10),token)
                require(status==200 and isinstance(body,dict) and isinstance(body.get("records"),list) and [normalize(r) for r in body["records"]]==expected,"ordered query mismatch")
                queries+=1
        status,_=request("GET","/api/records/v1/bench_posts/1")
        require(status in (401,403,404),"anonymous read not denied")
        result.update(ordinary_logins=2,positive_reads=positive,foreign_reads_denied=negative,anonymous_reads_denied=1,ordered_queries=queries)
        stage="ordered tenant pagination"
        import query_pages
        result["pagination"]={}
        query_pages.run("trailbase",f"http://127.0.0.1:{PORT}",manifest,tokens,result["pagination"])
        stage="ordinary logical relationship traversal"
        import query_relations
        result["relations"]={}
        query_relations.run("trailbase",f"http://127.0.0.1:{PORT}",manifest,tokens,result["relations"])
        stage="private auth mapping API absence"
        status,_=request("GET","/api/records/v1/bench_users/1",tokens[0])
        result["private_auth_map_http_status"]=status
        require(status == 405,"private auth map API must be absent (HTTP 405)")
        stage="owner update policy"
        # User 1 belongs to tenant A but does not own post 0.
        peer=users[1]
        status,body=request("POST","/api/auth/v1/login",body={"email":peer["email"],"password":passwords[peer["id"]]})
        require(status==200 and isinstance(body,dict) and isinstance(body.get("auth_token"),str) and body["auth_token"],"peer login failed")
        peer_token=body["auth_token"]
        baseline=rows[0]
        path=read_bench.record_path("trailbase",baseline)
        other=rows[1]
        other_path=read_bench.record_path("trailbase",other)
        owner= tokens[0]
        result["owner_update_policy"]={"denied":0,"persisted":0,"restored":0}
        evidence=result["owner_update_policy"]
        def verify(item_path,token,want):
            status,body=request("GET",item_path,token)
            require(status==200 and normalize(body)==want,"post integrity mismatch")
        # A positive peer read establishes that a denial is ownership-based,
        # not merely a denial of all access to the table.
        verify(path,peer_token,baseline)
        changed=dict(baseline,title="Bench owner update diagnostic")
        try:
            for actor,item_path,payload,reader,want in (
                (peer_token,path,{"title":"forbidden"},owner,baseline),
                (tokens[1],path,{"title":"forbidden"},owner,baseline),
                (None,path,{"title":"forbidden"},owner,baseline),
                (owner,other_path,{"title":"forbidden"},tokens[1],other),
                (owner,path,{"tenant_id":other["tenant_id"]},owner,baseline),
                (owner,path,{"author_id":peer["id"]},owner,baseline),
                (owner,path,{"category_id":next(r["id"] for r in dataset.rows("categories",manifest["post_count"],manifest["seed"]) if r["tenant_id"]==baseline["tenant_id"] and r["id"]!=baseline["category_id"])},owner,baseline),
                (owner,path,{"logical_id":"p000000000fffff"},owner,baseline),
                (owner,path,{"id":999999},owner,baseline),
            ):
                status,_=request("PATCH",item_path,actor,payload)
                require(status in (400,401,403,404,405,409,422),"forbidden mutation not denied")
                verify(item_path,reader,want)
                evidence["denied"]+=1
            status,_=request("PATCH",path,owner,{"title":changed["title"]})
            require(status==200,"owner update failed")
            verify(path,owner,changed)
            evidence["persisted"]+=1
            verify(path,peer_token,changed)
        finally:
            status,body=request("GET",path,owner)
            if status==200 and normalize(body)==changed:
                status,_=request("PATCH",path,owner,{"title":baseline["title"]})
                require(status==200,"owner restore failed")
                verify(path,owner,baseline)
                verify(path,peer_token,baseline)
                evidence["restored"]+=1
        require(evidence=={"denied":9,"persisted":1,"restored":1},"owner update evidence incomplete")
        stage="shared password login diagnostic"
        result["shared_auth_probe"]=auth_probe.probe("trailbase",f"http://127.0.0.1:{PORT}",manifest,0,0,users[0]["email"],passwords[users[0]["id"]])
        if not medium_seed_only:
            stage="real TrailBase realtime fanout"
            import realtime_repeat
            result["repeated_realtime"]={}
            realtime_repeat.run("trailbase",lambda receipt,deadline: trailbase_realtime.run(PORT,request,rows[:2],owner,peer_token,tokens[1],receipt),
                                result["repeated_realtime"])
            result["realtime"]=result["repeated_realtime"]["rounds"][0]["receipt"]
            stage="ordinary create read delete contract"
            def scan_crud():
                with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
                    db.row_factory=sqlite3.Row
                    return [dict(row) for row in db.execute("SELECT * FROM bench_crud ORDER BY id")]
            result["create_read_delete"]={}
            crud_records.run("trailbase",f"http://127.0.0.1:{PORT}",[owner,peer_token,tokens[1]],scan_crud,result["create_read_delete"])
            stage="repeated ordinary mutation diagnostics"
            import mutation_repeat
            result["repeated_crud"]={}
            mutation_repeat.repeat_crud("trailbase",f"http://127.0.0.1:{PORT}",[owner,peer_token,tokens[1]],
                                        scan_crud,result["repeated_crud"])
            result["serial_mixed"]={}
            mutation_repeat.mixed("trailbase",f"http://127.0.0.1:{PORT}",manifest,[owner,peer_token,tokens[1]],result["serial_mixed"])
            stage="native protected file diagnostic"
            import storage_repeat
            result["repeated_storage"]={}
            storage_repeat.run("trailbase",lambda receipt,deadline:
                               trailbase_storage.probe(PORT,depot,users[0],users[1],users[2],owner,peer_token,tokens[1],receipt),
                               result["repeated_storage"])
            result["storage"]=result["repeated_storage"]["rounds"][0]["receipt"]
            stage="bounded ordinary authentication concurrency"
            result["auth_concurrency"]={}
            auth_load.run("trailbase",f"http://127.0.0.1:{PORT}",manifest,
                          {x["id"]:{"email":x["email"],"password":passwords[x["id"]]} for x in users},
                          result["auth_concurrency"])
            stage="actual stack timed read and query"
            import live_timed
            result["timed"]={}
            live_timed.run("trailbase",f"http://127.0.0.1:{PORT}",out/"fixture",manifest,owner,out/"timed",result["timed"])
            stage="actual stack timed mixed"
            def scan_posts():
                with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
                    db.row_factory=sqlite3.Row
                    cursor=db.execute("SELECT * FROM bench_posts ORDER BY id")
                    count=0
                    for i,want in enumerate(dataset.rows("posts",manifest["post_count"],manifest["seed"]),1):
                        got=cursor.fetchone()
                        require(got is not None and got["id"]==i and got["logical_id"]==want["id"] and
                                all(got[k]==v for k,v in want.items() if k!="id"),"mixed canonical post mismatch")
                        count+=1
                    require(cursor.fetchone() is None,"extra mixed posts")
                    return count
            result["timed_mixed"]={}
            live_mixed.run("trailbase",f"http://127.0.0.1:{PORT}",out/"fixture",manifest,owner,out/"mixed",
                           result["timed_mixed"],scan_posts)
            # Preserve the historical single-trial receipt field without rerunning
            # the old workload or sharing its output directory.
            result["mixed"]=json.loads((out/"mixed"/"1"/"receipt.json").read_text())
        stage="independent full fixture restoration"
        db=sqlite3.connect(dbpath)
        try:
            db.row_factory=sqlite3.Row
            counts={}
            for table in dataset.TABLES:
                cursor=db.execute("SELECT * FROM bench_"+table+" ORDER BY id")
                n=0
                for i,want in enumerate(dataset.rows(table,manifest["post_count"],manifest["seed"]),1):
                    got=cursor.fetchone()
                    require(got is not None and got["id"]==i and got["logical_id"]==want["id"],"restored identity mismatch")
                    require(all(got[k]==v for k,v in want.items() if k!="id"),"restored field mismatch")
                    n+=1
                require(cursor.fetchone() is None,"extra persisted records after mixed")
                counts[table]=n
            require(counts==result["verified_rows"],"restored fixture count mismatch")
            result["independently_restored_rows"]=counts
        finally:
            db.close()
        if medium_seed_only:
            result["persisted_after"]=live_fixture_scan.sqlite_scan(dbpath,manifest,mapping)
            require(result["persisted_after"]==result["persisted_before"]==manifest["tables"],"medium fixture content mismatch")
            result["native_runtime_after"]={}
            native_runtime.capture(server.pid,binary,archive,PORT,result["native_runtime_after"],confirmed=True)
            for key in ("status","pid","process_start_ticks","binary_sha256","archive_binary_match","stable_snapshot"):
                require(result["native_runtime_after"].get(key)==result["native_runtime"].get(key),"native runtime generation changed")
            result["native_fixture_content_verified"]=True
        if shared:
            stage="native shared envelope after workload"
            result["native_runtime_after"]={}
            native_runtime.capture(server.pid,binary,archive,PORT,result["native_runtime_after"],confirmed=True)
            result["shared_envelope_after"]=native_envelope.capture(server.pid,result["native_runtime_after"])
            platform_envelope.check_continuity(result["shared_envelope_before"],result["shared_envelope_after"])
            result["shared_envelope_pre_post_match"]=True
        result.update(private_auth_map_denied=True,status="DIAGNOSTIC_PASS",ordinary_logins=2,positive_reads=positive,
                      foreign_reads_denied=negative,anonymous_reads_denied=1,ordered_queries=queries)
    except (ValueError,OSError,EOFError,KeyError,TypeError,sqlite3.Error,subprocess.SubprocessError,http.client.HTTPException) as e:
        result["failed_stage"]=stage
        result["failure_reason"]=str(e) if type(e) is ValueError and str(e) in (
            "TrailBase CLI command failed: migration","point-read mismatch","ordered query mismatch",
            "native password login failed","TrailBase process exited during startup","foreign read not denied",
            "anonymous read not denied","TrailBase API not ready","invalid record","private auth map API must be absent (HTTP 405)",*trailbase_realtime.REASONS) else type(e).__name__
    finally:
        if server is not None and shared:
            try:
                server.stop()
                result["shared_envelope_cleanup"]="PASS"
            except (ValueError,OSError,subprocess.SubprocessError):
                result.update(status="INCOMPLETE",shared_envelope_cleanup="FAIL")
        elif server is not None and server.poll() is None:
            server.terminate()
            try: server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        if medium_seed_only:
            result["process_cleanup"]="PASS" if server is not None and server.poll() is not None else "NOT_VERIFIED"
            if result["process_cleanup"]!="PASS": result["status"]="INCOMPLETE"
        if log_handle is not None:
            log_handle.close()
            if result["status"]!="DIAGNOSTIC_PASS":
                # Emit categories only; logs may include private boot credentials.
                log=(out/"server.private.log").read_text(errors="replace").lower()
                categories={"migration_history":("migration","divergent","missing version"),
                            "config_validation":("invalid config","config error","record api","access rule","textproto","parse error","invalid field"),
                            "socket_binding":("address already in use","failed to bind"),
                            "database":("sqlite error","database error","foreign key"),
                            "runtime":("panic","failed to initialize","permission denied","unsupported"),
                            "schema":("primary key","strict","column","table","schema")}
                result["startup_diagnostic_categories"]=[k for k,words in categories.items() if any(w in log for w in words)]
                result["startup_exit_code"]=server.returncode if server is not None else None
                # Fixed allowlist: never emit arbitrary raw log content.
                result["startup_matched_terms"]=sorted({w for words in categories.values() for w in words if w in log})
        for private_migration in (migration,storage_migration):
            if private_migration is not None and private_migration.is_file():
                private_migration.unlink()
        (out/"receipt.json").write_text(json.dumps(result,indent=2)+"\n")
        print(json.dumps(result,indent=2))
    return 0 if result["status"]=="DIAGNOSTIC_PASS" else 2


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary",required=True)
    p.add_argument("--archive",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--confirm-disposable",action="store_true")
    p.add_argument("--medium-seed-only",action="store_true")
    a=p.parse_args()
    if not a.confirm_disposable:
        raise SystemExit(2)
    raise SystemExit(run(Path(a.binary).resolve(strict=True),a.out,Path(a.archive).resolve(strict=True),a.medium_seed_only))
