"""Disposable live Supabase Auth/PostgREST/Postgres subset diagnostic, no ranking."""
import argparse
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from unittest.mock import patch
import uuid
from urllib.parse import urlencode

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dataset
import seed_supabase
import read_bench
import supabase_storage
import auth_load
import live_mixed
import phase03_topology
import sources

PIN="d65dacdb74d173f73839c98c09d74ddcc88a6502"
SERVICES=("db","auth","rest","realtime","storage","imgproxy")
REALTIME_PORT=18401
AUTH_PORT=18999
REST_PORT=18300


def check(condition, message):
    if not condition:
        raise ValueError(message)


def cmd(args, cwd=None, timeout=30, input=None):
    p=subprocess.run(args,cwd=cwd,input=input,text=True,stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE,timeout=timeout,check=False)
    check(p.returncode==0,"subprocess failed: "+args[0])
    return p.stdout


def request(port, method, path, token, body=None, prefer=None):
    headers={"Authorization":"Bearer "+token,"Content-Type":"application/json","Accept":"application/json"}
    if prefer:
        headers["Prefer"]=prefer
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
    try:
        conn.request(method,path,body=json.dumps(body).encode() if body is not None else None,headers=headers)
        response=conn.getresponse()
        raw=response.read(2*1024*1024+1)
        check(len(raw)<=2*1024*1024,"oversized response")
        return response.status,json.loads(raw) if raw and response.status in (200,201) else None
    finally:
        conn.close()


def point(row):
    return "/bench_posts?"+urlencode({"id":"eq."+row["id"],"select":",".join(row)})


def persisted(stack,compose,sql):
    return cmd(compose+["exec","-T","db","psql","-X","-q","-A","-t","-v","ON_ERROR_STOP=1","-U","postgres","-d","postgres"],
               cwd=stack,timeout=30,input=sql)


def run(source,out):
    check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
          "fresh hosted CI required")
    source=Path(source).resolve(strict=True)
    check(cmd(["git","rev-parse","HEAD"],source).strip()==PIN,"wrong upstream commit")
    check(not cmd(["git","status","--porcelain"],source).strip(),"source checkout not clean")
    source_receipt=sources.verify_source("supabase",source)
    stack=source/"docker"
    check(not (stack/".env").exists() and not (stack/"volumes/db/data").exists(),"fresh checkout required")
    out=Path(out).resolve()
    out.mkdir(mode=0o700,exist_ok=False)
    result={"kind":"LIVE_SUPABASE_CORE_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,
            "source_commit":PIN,"services":list(SERVICES),"topology":"direct loopback APIs; no gateway"}
    stage="generate disposable config"
    compose=None
    try:
        envfile=stack/".env"
        with os.fdopen(os.open(envfile,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as f:
            f.write((stack/".env.example").read_text())
        cmd(["sh","utils/generate-keys.sh","--update-env"],stack,timeout=20)
        values={}
        for line in envfile.read_text().splitlines():
            if line and not line.startswith("#") and "=" in line:
                k,v=line.split("=",1)
                values[k]=v
        for key in ("ANON_KEY","SERVICE_ROLE_KEY","JWT_SECRET","POSTGRES_PASSWORD"):
            check(bool(values.get(key)),"missing generated key")
        full=json.loads(cmd(["docker","compose","--env-file",str(envfile),"-f","docker-compose.yml","config","--format","json"],stack))
        stage="verify pinned official default topology declaration"
        result["official_topology_source_inventory"]=phase03_topology.inspect_supabase(full,source_receipt,SERVICES)
        selected={k:full["services"][k] for k in SERVICES}
        for k,s in selected.items():
            s.pop("container_name",None)
            s["restart"]="no"
            s.pop("ports",None)
            check(set(s.get("depends_on",{})).issubset(SERVICES),"unexpected external dependency")
            check(not s.get("privileged",False),"privileged service refused")
        selected["storage"]["ports"]=[{"host_ip":"127.0.0.1","published":str(supabase_storage.PORT),"target":5000,"protocol":"tcp"}]
        selected["realtime"]["ports"]=[{"host_ip":"127.0.0.1","published":str(REALTIME_PORT),"target":4000,"protocol":"tcp"}]
        selected["realtime"]["hostname"]="realtime-dev.supabase-realtime"
        selected["auth"]["ports"]=[{"host_ip":"127.0.0.1","published":str(AUTH_PORT),"target":9999,"protocol":"tcp"}]
        selected["rest"]["ports"]=[{"host_ip":"127.0.0.1","published":str(REST_PORT),"target":3000,"protocol":"tcp"}]
        selected["auth"]["environment"].update(API_EXTERNAL_URL="http://127.0.0.1:"+str(AUTH_PORT),
            GOTRUE_JWT_ISSUER="http://127.0.0.1:"+str(AUTH_PORT),GOTRUE_SITE_URL="http://127.0.0.1:18300",
            GOTRUE_DISABLE_SIGNUP="true",GOTRUE_EXTERNAL_ANONYMOUS_USERS_ENABLED="false",GOTRUE_EXTERNAL_PHONE_ENABLED="false")
        core={"name":"rbbench-supa-"+secrets.token_hex(5),"services":selected,
              "networks":{"default":{}},"volumes":{k:v for k,v in full.get("volumes",{}).items() if k=="db-config"}}
        # Compose's resolved volume name can otherwise retain the upstream project name.
        if "db-config" in core["volumes"]:
            core["volumes"]["db-config"]={}
        conf=out/"compose.private.json"
        with os.fdopen(os.open(conf,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as f:
            json.dump(core,f)
        compose=["docker","compose","-p",core["name"],"-f",str(conf)]
        stage="start official core services"
        cmd(compose+["up","-d","--wait","--wait-timeout","90"],stack,timeout=240)
        result["images"]={k:{"tag":selected[k]["image"],"image_id":cmd(["docker","inspect","--format","{{.Image}}",
                         cmd(compose+["ps","-q",k],stack).strip()]).strip()} for k in SERVICES}
        stage="create native users"
        with patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":live_mixed.POSTS}}):
            manifest=dataset.generate(out/"fixture")
            result["fixture"]=manifest
            users=list(dataset.rows("users",manifest["post_count"],manifest["seed"]))
            mapping={}
            passwords={}
            for u in users:
                password=secrets.token_urlsafe(24)
                status,body=request(AUTH_PORT,"POST","/admin/users",values["SERVICE_ROLE_KEY"],
                                    {"email":u["email"],"password":password,"email_confirm":True})
                check(status in (200,201) and isinstance(body,dict) and body.get("email")==u["email"],"native account creation failed")
                mapping[u["id"]]=str(uuid.UUID(body["id"]))
                passwords[u["id"]]=password
            mapfile=out/"auth-map.json"
            with os.fdopen(os.open(mapfile,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as f:
                json.dump(mapping,f)
            seed_supabase.export_sql(out/"fixture",mapfile,out/"fixture.sql",True)
        stage="import and verify canonical rows"
        persisted(stack,compose,(out/"fixture.sql").read_text())
        import crud_records
        persisted(stack,compose,crud_records.PG_SCHEMA)
        counts={}
        for table in dataset.TABLES:
            columns=seed_supabase.COLUMNS[table]
            selected_columns=[c for c in columns if c!="auth_id"]
            query="SELECT row_to_json(q) FROM (SELECT "+",".join(selected_columns)+" FROM public.bench_"+table+" ORDER BY id) q;"
            rows=[json.loads(line) for line in persisted(stack,compose,query).splitlines() if line]
            expected=list(dataset.rows(table,manifest["post_count"],manifest["seed"]))
            check(rows==expected,"persisted canonical rows mismatch")
            counts[table]=len(rows)
        result["verified_rows"]=counts
        stage="ordinary-user password login and API probes"
        tokens=[]
        for i in (0,2):
            u=users[i]
            status,body=request(AUTH_PORT,"POST","/token?grant_type=password",values["ANON_KEY"],
                                {"email":u["email"],"password":passwords[u["id"]]})
            check(status==200 and isinstance(body,dict) and body.get("user",{}).get("id")==mapping[u["id"]],"password login failed")
            tokens.append(body["access_token"])
        posts=list(dataset.rows("posts",manifest["post_count"],manifest["seed"]))
        positive=foreign=queries=0
        for tenant,token in enumerate(tokens):
            own=[r for r in posts if r["tenant_id"]==dataset.record_id("t",tenant)]
            for row in own:
                status,body=request(REST_PORT,"GET",point(row),token)
                check(status==200 and body==[row],"authorized record mismatch")
                positive+=1
            status,body=request(REST_PORT,"GET",point(posts[1-tenant]),token)
            check(status==200 and body==[],"cross-tenant record exposed")
            foreign+=1
            for threshold in (0,250000,500000,750000):
                wanted=sorted((r for r in own if r["n"]>=threshold),key=lambda r:(r["n"],r["id"]))[:10]
                path="/bench_posts?"+urlencode({"n":"gte."+str(threshold),"order":"n.asc,id.asc","limit":10,"select":",".join(posts[0])})
                status,body=request(REST_PORT,"GET",path,token)
                check(status==200 and body==wanted,"ordered query mismatch")
                queries+=1
        status,body=request(REST_PORT,"GET",point(posts[0]),values["ANON_KEY"])
        check(status==200 and body==[],"anonymous record exposed")
        stage="ordered tenant pagination"
        import query_pages
        result["pagination"]={}
        query_pages.run("supabase",f"http://127.0.0.1:{REST_PORT}",manifest,tokens,result["pagination"],
                        anon_key=values["ANON_KEY"],direct_rest=True)
        stage="ordinary logical relationship traversal"
        import query_relations
        result["relations"]={}
        query_relations.run("supabase",f"http://127.0.0.1:{REST_PORT}",manifest,tokens,result["relations"],
                            anon_key=values["ANON_KEY"],direct_rest=True)
        stage="owner mutation and restoration"
        a,b=posts[:2]
        status,body=request(REST_PORT,"PATCH",point(b),tokens[0],{"title":"Forbidden"},"return=representation")
        check(status==200 and body==[],"cross-tenant mutation accepted")
        status,body=request(REST_PORT,"PATCH",point(a),tokens[0],{"title":"Native diagnostic update"},"return=representation")
        changed=dict(a,title="Native diagnostic update")
        check(status==200 and body==[changed],"owner mutation failed")
        check(request(REST_PORT,"GET",point(a),tokens[0])==(200,[changed]),"owner mutation not persisted")
        check(request(REST_PORT,"PATCH",point(a),tokens[0],{"title":a["title"]},"return=representation")==(200,[a]),"owner restore failed")
        check(request(REST_PORT,"GET",point(a),tokens[0])==(200,[a]),"owner restore not persisted")
        check(request(REST_PORT,"GET",point(b),tokens[1])==(200,[b]),"foreign mutation persisted")
        stage="native Realtime RLS fanout"
        check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
              "Realtime diagnostic requires fresh hosted CI")
        # Publication setup only; no changes to ordinary-user grants or RLS.
        persisted(stack,compose,"ALTER PUBLICATION supabase_realtime ADD TABLE public.bench_posts;")
        peer=users[1]
        status,body=request(AUTH_PORT,"POST","/token?grant_type=password",values["ANON_KEY"],
                            {"email":peer["email"],"password":passwords[peer["id"]]})
        check(status==200 and isinstance(body,dict) and body.get("user",{}).get("id")==mapping[peer["id"]],"peer login failed")
        peer_token=body["access_token"]
        node_input={"rows":posts[:2],"tokens":[tokens[0],peer_token,tokens[1]],"anon":values["ANON_KEY"]}
        script=Path(__file__).resolve().parents[1]/"workloads/supabase-realtime.mjs"
        import realtime_repeat
        result["repeated_realtime"]={}
        realtime_repeat.run("supabase",lambda receipt,deadline: realtime_repeat.node_round(script,node_input,receipt,deadline,85),
                            result["repeated_realtime"])
        result["realtime"]=result["repeated_realtime"]["rounds"][0]["receipt"]
        stage="ordinary create read delete contract"
        def scan_crud():
            return [json.loads(line) for line in persisted(stack,compose,"SELECT row_to_json(q) FROM public.bench_crud q ORDER BY id;").splitlines() if line]
        result["create_read_delete"]={}
        crud_records.run("supabase",f"http://127.0.0.1:{REST_PORT}",[tokens[0],peer_token,tokens[1]],
                         scan_crud,result["create_read_delete"],anon_key=values["ANON_KEY"])
        stage="repeated ordinary mutation diagnostics"
        import mutation_repeat
        result["repeated_crud"]={}
        mutation_repeat.repeat_crud("supabase",f"http://127.0.0.1:{REST_PORT}",[tokens[0],peer_token,tokens[1]],
                                    scan_crud,result["repeated_crud"],anon_key=values["ANON_KEY"])
        result["serial_mixed"]={}
        mutation_repeat.mixed("supabase",f"http://127.0.0.1:{REST_PORT}",manifest,[tokens[0],peer_token,tokens[1]],
                              result["serial_mixed"],anon_key=values["ANON_KEY"])
        stage="native protected storage"
        import storage_repeat
        result["repeated_storage"]={}
        def storage_round(receipt,deadline):
            supabase_storage.probe(values["SERVICE_ROLE_KEY"],values["ANON_KEY"],tokens[0],peer_token,tokens[1],
                                   mapping[users[0]["id"]],users[0]["tenant_id"],users[2]["tenant_id"],
                                   lambda sql:persisted(stack,compose,sql),receipt)
        storage_repeat.run("supabase",storage_round,result["repeated_storage"])
        result["storage"]=result["repeated_storage"]["rounds"][0]["receipt"]
        stage="bounded ordinary authentication concurrency"
        result["auth_concurrency"]={}
        auth_load.run("supabase",f"http://127.0.0.1:{REST_PORT}",manifest,
                      {x["id"]:{"email":x["email"],"password":passwords[x["id"]]} for x in users},
                      result["auth_concurrency"],anon_key=values["ANON_KEY"],
                      supabase_auth_origin=f"http://127.0.0.1:{AUTH_PORT}")
        stage="actual stack timed read and query"
        import live_timed
        result["timed"]={}
        live_timed.run("supabase",f"http://127.0.0.1:{REST_PORT}",out/"fixture",manifest,tokens[0],
                       out/"timed",result["timed"],anon_key=values["ANON_KEY"],direct_rest=True)
        stage="actual stack timed mixed"
        def scan_posts():
            query="SELECT row_to_json(q) FROM (SELECT "+",".join(read_bench.FIELDS)+" FROM public.bench_posts ORDER BY id) q;"
            rows=[json.loads(line) for line in persisted(stack,compose,query).splitlines() if line]
            check(rows==posts,"mixed canonical post mismatch")
            return len(rows)
        result["timed_mixed"]={}
        live_mixed.run("supabase",f"http://127.0.0.1:{REST_PORT}",out/"fixture",manifest,tokens[0],
                       out/"mixed",result["timed_mixed"],scan_posts,anon_key=values["ANON_KEY"])
        stage="independent fixture verification after Realtime, Storage and mixed"
        for table in dataset.TABLES:
            cols=[c for c in seed_supabase.COLUMNS[table] if c!="auth_id"]
            query="SELECT row_to_json(q) FROM (SELECT "+",".join(cols)+" FROM public.bench_"+table+" ORDER BY id) q;"
            rows=[json.loads(line) for line in persisted(stack,compose,query).splitlines() if line]
            check(rows==list(dataset.rows(table,manifest["post_count"],manifest["seed"])),"post-Realtime canonical mismatch")
        result["independently_restored_rows"]=counts
        stage="runtime image identity observation"
        import runtime_inventory
        result["runtime_observation"]={}
        runtime_inventory.observe_ci("supabase",core["name"],f"http://127.0.0.1:{REST_PORT}",
                                     core["services"],out/"runtime",result["runtime_observation"])
        result.update(ordinary_logins=2,positive_reads=positive,foreign_reads_denied=foreign,
                      anonymous_reads_denied=1,ordered_queries=queries,owner_update_restored=True,
                      cross_tenant_update_denied=True,status="DIAGNOSTIC_PASS")
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError,http.client.HTTPException) as e:
        result["failed_stage"]=stage
        result["failure_class"]=type(e).__name__
    finally:
        if compose:
            try:
                cmd(compose+["down","--volumes"],stack,timeout=30)
                result["cleanup"]="PASS"
            except (ValueError,OSError,subprocess.SubprocessError):
                result["cleanup"]="FAIL"
                result["status"]="INCOMPLETE"
        (out/"receipt.json").write_text(json.dumps(result,indent=2)+"\n")
        print(json.dumps(result,indent=2))
    return 0 if result["status"]=="DIAGNOSTIC_PASS" else 2


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    if not a.confirm_disposable:
        raise SystemExit(2)
    raise SystemExit(run(a.source,a.out))
