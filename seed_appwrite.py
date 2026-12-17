#!/usr/bin/env python3
"""Live Appwrite 2.8 diagnostic on a fresh, local, operator-provisioned project."""
import argparse
import base64
import binascii
import http.client
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from unittest.mock import patch
from urllib.parse import urlsplit, unquote, urlencode
import itertools
import live_fixture_scan

import competitor_fixtures as fixtures
import dataset
import read_bench

RELEASE="2.8.0"
DB="/v1/tablesdb/bench"
ID_PATTERN=r"rbbench-[a-z0-9][a-z0-9-]{2,24}"


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def guard(origin, compose_project, project):
    check(bool(re.fullmatch(ID_PATTERN,compose_project)) and bool(re.fullmatch(ID_PATTERN,project)), "disposable project names required")
    read_bench.target_origin(origin)
    u=urlsplit(origin)
    check(u.hostname=="127.0.0.1","IPv4 loopback required")
    def docker(*args):
        return subprocess.run(["docker","--host","unix:///var/run/docker.sock",*args],
                              check=True,capture_output=True,text=True,timeout=10).stdout.strip()
    def container(service):
        ids=docker("ps","--filter","label=com.docker.compose.project="+compose_project,
                   "--filter","label=com.docker.compose.service="+service,"--format","{{.ID}}").splitlines()
        check(len(ids)==1 and bool(re.fullmatch(r"[a-f0-9]{12,64}",ids[0])),"expected one running official service")
        return ids[0]
    app=container("appwrite")
    gateway=container("traefik")
    check(docker("inspect","--format","{{.Config.Image}}",app)=="appwrite/appwrite:"+RELEASE,"unexpected Appwrite image tag")
    ports=json.loads(docker("inspect","--format","{{json .NetworkSettings.Ports}}",gateway))
    check(ports.get("80/tcp")==[{"HostIp":"127.0.0.1","HostPort":str(u.port)}],"gateway is not bound to the requested loopback port")
    # Reject externally published gateway endpoints in the diagnostic setup.
    for bindings in ports.values():
        check(all(b.get("HostIp") in ("127.0.0.1","::1") for b in (bindings or [])),"non-loopback gateway binding")
    return u.port


class Client:
    def __init__(self,port,project,seconds,host="127.0.0.1"):
        self.port=port
        self.host=host
        self.project=project
        self.deadline=time.monotonic()+seconds

    def request(self,method,path,body=None,*,key=None,jwt=None,cookie=None):
        check(path.startswith("/v1/") and not path.startswith("//"),"invalid API path")
        check(sum(v is not None for v in (key,jwt,cookie))<=1,"credential classes must not be mixed")
        remaining=self.deadline-time.monotonic()
        check(remaining>0,"setup deadline exceeded")
        headers={"Content-Type":"application/json","Accept":"application/json",
                 "X-Appwrite-Project":self.project,"Origin":"http://localhost"}
        for name,value in (("X-Appwrite-Key",key),("X-Appwrite-JWT",jwt),("Cookie",cookie)):
            if value is not None:
                check(isinstance(value,str) and value and len(value)<=8192 and not re.search(r"[\r\n]",value),"invalid credential")
                headers[name]=value
        conn=http.client.HTTPConnection(self.host,self.port,timeout=min(10,remaining))
        try:
            conn.request(method,path,body=json.dumps(body).encode() if body is not None else None,headers=headers)
            response=conn.getresponse()
            raw=response.read(2*1024*1024+1)
            check(len(raw)<=2*1024*1024,"oversized response")
            check(time.monotonic()<=self.deadline,"setup deadline exceeded")
            return response.status,json.loads(raw) if raw and response.status in (200,201,202) else None,response.getheaders()
        finally:
            conn.close()


def ok(client,method,path,status,body=None,**auth):
    code,result,_=client.request(method,path,body,**auth)
    check(code in status,f"{method} request failed (HTTP {code})")
    check(isinstance(result,dict),"invalid API response")
    return result


def table_path(table):
    return DB+"/tables/bench_"+table


def table_spec(table,manifest):
    row=next(dataset.rows(table,manifest["post_count"],manifest["seed"]))
    sizes={"name":128,"username":64,"email":254,"title":128,"body":512,
           "tenant_id":15,"author_id":15,"category_id":15,"post_id":15}
    columns=[]
    for k,v in row.items():
        if k=="id":
            continue
        c={"key":k,"required":True,"type":"boolean" if type(v) is bool else "integer" if type(v) is int else "varchar"}
        if c["type"]=="varchar":
            c["size"]=sizes[k]
        columns.append(c)
    return {"tableId":"bench_"+table,"name":"bench_"+table,"permissions":[],
            "rowSecurity":True,"enabled":True,"columns":columns}


def wait_available(client,path,key):
    deadline=min(client.deadline,time.monotonic()+45)
    while time.monotonic()<deadline:
        status,result,_=client.request("GET",path,key=key)
        if status==200:
            check(isinstance(result,dict),"invalid readiness response")
            state=result.get("status")
            if state=="available":
                return
            check(state in ("processing","pending"),"schema object failed")
        else:
            check(status==404,f"schema readiness failed (HTTP {status})")
        time.sleep(0.3)
    raise ValueError("schema readiness deadline exceeded")


def match(row,want):
    return isinstance(row,dict) and row.get("$id")==want["id"] and all(
        k in row and type(row[k]) is type(v) and row[k]==v for k,v in want.items() if k!="id")


def session_cookie(headers,project):
    name="a_session_"+project
    for key,value in headers:
        if key.lower()=="set-cookie":
            jar=SimpleCookie()
            jar.load(value)
            if name in jar:
                return name+"="+jar[name].coded_value
    raise ValueError("session cookie missing")


def realtime_session(cookie,project,user_id):
    """Convert the HTTP cookie wire representation to the native Store token.

    The HTTP adapter URL-encodes the base64 Store value; the WebSocket
    Authentication handler decodes base64 directly. Keep HTTP cookies intact.
    Never include the decoded token or its fields in errors or receipts.
    """
    name="a_session_"+project
    jar=SimpleCookie()
    try:
        jar.load(cookie)
        check(name in jar,"Realtime session cookie missing")
        token=unquote(jar[name].value,encoding="ascii",errors="strict")
        check(0<len(token)<=2048,"invalid Realtime session encoding")
        raw=base64.b64decode(token,validate=True)
        check(base64.b64encode(raw).decode("ascii")==token,"invalid Realtime session encoding")
        decoded=json.loads(raw)
        check(isinstance(decoded,dict) and decoded.get("id")==user_id
              and isinstance(decoded.get("secret"),str) and bool(decoded["secret"]),
              "Realtime session identity mismatch")
    except (ValueError,TypeError,KeyError,UnicodeError,binascii.Error):
        raise ValueError("invalid Realtime session encoding or identity") from None
    return token


def login(client,user,password):
    code,body,headers=client.request("POST","/v1/account/sessions/email",
                                     {"email":user["email"],"password":password})
    check(code==201 and isinstance(body,dict) and body.get("userId")==user["id"],"ordinary login failed")
    cookie=session_cookie(headers,client.project)
    account=ok(client,"GET","/v1/account",(200,),cookie=cookie)
    check(account.get("$id")==user["id"] and account.get("email")==user["email"],"ordinary identity mismatch")
    jwt=ok(client,"POST","/v1/account/jwts",(201,),{},cookie=cookie).get("jwt")
    check(isinstance(jwt,str) and jwt,"JWT missing")
    return cookie,jwt


# Pinned Appwrite 2.8.0 upstream Create.php and app/init/constants.php:
# POST /rows with {"rows":[{"$id":...,"$permissions":[...],...fields}]},
# default APP_LIMIT_DATABASE_BATCH=100; only the scoped setup key may bulk create.
BULK_SIZE=100
# Pinned XList.php uses count(..., APP_LIMIT_COUNT); constants.php caps it at 5000.
LIST_COUNT_CAP=5000

def bulk_body(payloads):
    check(1<=len(payloads)<=BULK_SIZE,"invalid bulk size")
    return {"rows":[{"$id":p["rowId"],"$permissions":p["permissions"],**p["data"]} for p in payloads]}


def canonical_row(saved,payload):
    want={"id":payload["rowId"],**payload["data"]}
    check(match(saved,want) and isinstance(saved.get("$permissions"),list)
          and sorted(saved["$permissions"])==sorted(payload["permissions"]),"persisted row or ACL mismatch")
    return {"id":saved["$id"],**{k:saved[k] for k in payload["data"]}}


def verify_bulk_ack(payloads,response):
    rows=response.get("rows")
    check(isinstance(rows,list) and len(rows)==len(payloads) and response.get("total")==len(payloads),
          "bulk acknowledgement count mismatch")
    by_id={r["$id"]:r for r in rows}
    check(len(by_id)==len(payloads) and set(by_id)=={p["rowId"] for p in payloads},"bulk acknowledgement identity mismatch")
    for p in payloads: canonical_row(by_id[p["rowId"]],p)


def scan_table(client,table,manifest,mapping,key):
    payloads=iter(fixtures.appwrite_rows(table,manifest,mapping))
    expected=manifest["tables"][table]["rows"]
    def observed():
        cursor=None
        count=0
        while True:
            queries=[{"method":"orderAsc","attribute":"$id","values":[]},{"method":"limit","values":[BULK_SIZE]}]
            if cursor is not None:
                queries.append({"method":"cursorAfter","values":[cursor]})
            path=table_path(table)+"/rows?"+urlencode([(f"queries[{i}]",json.dumps(q,separators=(",",":"))) for i,q in enumerate(queries)]
                                                       +[("ttl",0),("total","true" if cursor is None else "false")])
            reply=ok(client,"GET",path,(200,),key=key)
            if cursor is None:
                check(type(reply.get("total")) is int and reply["total"]==min(expected,LIST_COUNT_CAP),
                      "persisted capped count mismatch")
            rows=reply.get("rows")
            check(isinstance(rows,list) and len(rows)<=BULK_SIZE,"invalid list response")
            for row in rows:
                payload=next(payloads,None)
                check(payload is not None,"extra persisted row")
                canonical=canonical_row(row,payload)
                check(cursor is None or canonical["id"]>cursor,"cursor did not advance")
                cursor=canonical["id"]
                count+=1
                yield canonical
            if len(rows)<BULK_SIZE: break
        check(count==expected and next(payloads,None) is None,"truncated scan")
    return live_fixture_scan.verify_rows(table,manifest,observed())


def write_credentials(path,users,passwords):
    """Persist each ordinary user's login for later token acquisition: owner-only, created once."""
    payload={u["id"]:{"email":u["email"],"password":passwords[u["id"]]} for u in users}
    with fixtures.private_file(path) as fp:
        json.dump(payload,fp)


def seed(client,manifest,key,receipt,write_contract=False,realtime=False,storage=False,auth_concurrency=False,pagination=False,timed_fixture=None,*,medium_seed_only=False,admit_medium=None,credentials_path=None):
    stage="verify fresh project"
    sessions=[]
    ordinary_tokens={}
    ordinary_cookies={}
    try:
        if medium_seed_only:
            import fixture_admission
            # The official CI guard stays in force unless a local admission is supplied.
            if admit_medium is None:
                live_fixture_scan.guard_medium(os.environ.get("BENCH_SHARED_ENVELOPE")=="true")
            else:
                admit_medium()
            fixture_admission.scope(manifest)
            check(not any((write_contract,realtime,storage,auth_concurrency,pagination,timed_fixture)),"medium seed-only cannot run timed features")
            receipt.update(kind="APPWRITE_MEDIUM_NATIVE_SEED",timed_workloads="NOT_RUN",persisted_before={},persisted_after={},
                           acknowledged_rows={})
        if write_contract or realtime or storage or auth_concurrency or pagination or timed_fixture is not None:
            check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
                  "write contract requires fresh hosted CI")
        ver=ok(client,"GET","/v1/health/version",(200,),key=key)
        check(ver.get("version")==RELEASE,"Appwrite version mismatch")
        check(ok(client,"GET","/v1/users",(200,),key=key).get("total")==0,"fresh empty project users required")
        check(ok(client,"GET","/v1/tablesdb",(200,),key=key).get("total")==0,"fresh empty project databases required")
        stage="create native users"
        users=fixtures.canonical_users(manifest)
        passwords={}
        mapping={}
        for u in users:
            password=secrets.token_urlsafe(24)
            result=ok(client,"POST","/v1/users",(201,),{"userId":u["id"],"email":u["email"],
                          "password":password,"name":u["username"]},key=key)
            check(result.get("$id")==u["id"] and result.get("email")==u["email"],"user identity mismatch")
            mapping[u["id"]]=u["id"]
            passwords[u["id"]]=password
        if credentials_path is not None:
            write_credentials(credentials_path,users,passwords)
        stage="create database and schema"
        check(ok(client,"POST","/v1/tablesdb",(201,),{"databaseId":"bench","name":"bench"},key=key).get("$id")=="bench","database identity mismatch")
        for table in dataset.TABLES:
            spec=table_spec(table,manifest)
            created=ok(client,"POST",DB+"/tables",(201,202),spec,key=key)
            check(created.get("$id")==spec["tableId"] and created.get("rowSecurity") is True
                  and created.get("$permissions")==[],"table ACL mismatch")
            for col in spec["columns"]:
                wait_available(client,table_path(table)+"/columns/"+col["key"],key)
        for index,columns in (("tenant_n",["tenant_id","n"]),("numeric_n",["n"])):
            p=table_path("posts")+"/indexes"
            ok(client,"POST",p,(201,202),{"key":index,"type":"key","columns":columns,"orders":["ASC"]*len(columns)},key=key)
            wait_available(client,p+"/"+index,key)
        stage="import and verify all rows"
        receipt["verified_rows"]={}
        for table in dataset.TABLES:
            p=table_path(table)+"/rows"
            if medium_seed_only:
                payloads=iter(fixtures.appwrite_rows(table,manifest,mapping))
                count=0
                stage=f"bulk import {table}"
                receipt["acknowledged_rows"][table]=0
                while batch:=list(itertools.islice(payloads,BULK_SIZE)):
                    verify_bulk_ack(batch,ok(client,"POST",p,(201,),bulk_body(batch),key=key))
                    count+=len(batch)
                    receipt["acknowledged_rows"][table]=count
                check(count==manifest["tables"][table]["rows"],"bulk import count mismatch")
                stage=f"scan before {table}"
                receipt["persisted_before"][table]=scan_table(client,table,manifest,mapping,key)
                receipt["verified_rows"][table]=count
                continue
            count=0
            for payload,want in zip(fixtures.appwrite_rows(table,manifest,mapping),
                                   dataset.rows(table,manifest["post_count"],manifest["seed"])):
                created=ok(client,"POST",p,(201,),payload,key=key)
                check(match(created,want),"row acknowledgement mismatch")
                saved=ok(client,"GET",p+"/"+payload["rowId"],(200,),key=key)
                check(match(saved,want) and sorted(saved.get("$permissions",[]))==sorted(payload["permissions"]),
                      "persisted row or ACL mismatch")
                count+=1
            check(count==manifest["tables"][table]["rows"],"import count mismatch")
            check(ok(client,"GET",p,(200,),key=key).get("total")==count,"persisted count mismatch")
            receipt["verified_rows"][table]=count
        receipt.update(ordinary_logins=0,positive_reads=0,foreign_reads_denied=0,
                       anonymous_reads_denied=0,forbidden_updates_denied=0,ordered_queries=0)
        posts=list(dataset.rows("posts",manifest["post_count"],manifest["seed"]))
        for i in (0,2):
            user=users[i]
            stage="ordinary password login and JWT"
            cookie,jwt=login(client,user,passwords[user["id"]])
            sessions.append(cookie)
            ordinary_tokens[i]=jwt
            ordinary_cookies[i]=cookie
            receipt["ordinary_logins"]+=1
            tenant=user["tenant_id"]
            own=[r for r in posts if r["tenant_id"]==tenant]
            foreign=next(r for r in posts if r["tenant_id"]!=tenant)
            stage="ordinary authorized point read"
            check(match(ok(client,"GET",read_bench.record_path("appwrite",own[0]),(200,),jwt=jwt),own[0]),"positive read mismatch")
            receipt["positive_reads"]+=1
            stage="ordinary cross-tenant denial"
            status,_,_=client.request("GET",read_bench.record_path("appwrite",foreign),jwt=jwt)
            check(status in (401,403,404),"foreign read not denied")
            receipt["foreign_reads_denied"]+=1
            stage="anonymous read denial"
            status,_,_=client.request("GET",read_bench.record_path("appwrite",own[0]))
            check(status in (401,403,404),"anonymous read not denied")
            receipt["anonymous_reads_denied"]+=1
            stage="read-only mutation denial and persistence"
            status,_,_=client.request("PATCH",read_bench.record_path("appwrite",own[0]),{"data":{"title":"Forbidden"}},jwt=jwt)
            check(status in (401,403,404),"read-only row mutation not denied")
            check(match(ok(client,"GET",read_bench.record_path("appwrite",own[0]),(200,),key=key),own[0]),"forbidden mutation persisted")
            receipt["forbidden_updates_denied"]+=1
            stage="ordinary ordered query"
            for threshold in (0,250000,500000,750000):
                wanted=sorted((r for r in own if r["n"]>=threshold),key=lambda r:(r["n"],r["id"]))[:10]
                got=ok(client,"GET",read_bench.query_path("appwrite",threshold,10),(200,),jwt=jwt).get("rows")
                check(isinstance(got,list) and len(got)==len(wanted) and all(match(a,b) for a,b in zip(got,wanted)),
                      "ordered query mismatch")
                receipt["ordered_queries"]+=1
        check(all(receipt[k]==n for k,n in {"ordinary_logins":2,"positive_reads":2,"foreign_reads_denied":2,
                  "anonymous_reads_denied":2,"forbidden_updates_denied":2,"ordered_queries":8}.items()),"probe accounting mismatch")
        stage="shared password login diagnostic"
        import auth_probe
        receipt["shared_auth_probe"]=auth_probe.probe("appwrite",f"http://127.0.0.1:{client.port}",manifest,0,0,users[0]["email"],passwords[users[0]["id"]],appwrite_project=client.project)
        if write_contract or realtime:
            stage="same tenant peer login"
            peer_cookie,peer_jwt=login(client,users[1],passwords[users[1]["id"]])
            sessions.append(peer_cookie)
            ordinary_cookies[1]=peer_cookie
        if write_contract:
            stage="isolated Appwrite write contract"
            import appwrite_write_contract
            receipt["write_contract"]=appwrite_write_contract.probe(client,key,manifest,users,ordinary_tokens[0],
                                                                    peer_jwt,ordinary_tokens[2])
            stage="isolated Appwrite create/delete contract"
            import appwrite_create_contract
            check(client.deadline-time.monotonic()>105,"insufficient setup deadline for create contract")
            receipt["create_read_delete"]={}
            appwrite_create_contract.probe(client,key,users,ordinary_tokens[0],peer_jwt,ordinary_tokens[2],receipt["create_read_delete"])
        if realtime:
            stage="native Appwrite Realtime ACL fanout"
            check(client.project=="rbbench-appwrite-ci" and client.port==18080,"isolated official CI project required")
            check(client.deadline-time.monotonic()>185,"insufficient setup deadline for repeated Realtime")
            # Pass ordinary sessions and scoped producer key through private stdin,
            # never command-line arguments, environment, URL query or receipts.
            rows=posts[:2]
            payload={"rows":rows,"users":[users[i]["id"] for i in (0,1,2)],
                     "sessions":[realtime_session(ordinary_cookies[i],client.project,users[i]["id"]) for i in (0,1,2)],
                     "key":key,"permissions":[p["permissions"] for p in list(fixtures.appwrite_rows("posts",manifest,mapping))[:2]]}
            script=Path(__file__).resolve().parent/"workloads/appwrite-realtime.mjs"
            import realtime_repeat
            receipt["repeated_realtime"]={}
            realtime_repeat.run("appwrite",lambda result,deadline: realtime_repeat.node_round(script,payload,result,deadline,60),
                                receipt["repeated_realtime"])
            receipt["realtime"]=receipt["repeated_realtime"]["rounds"][0]["receipt"]
            stage="post-Realtime row and ACL verification"
            count=0
            for table in dataset.TABLES:
                p=table_path(table)+"/rows"
                # Only the two selected posts were updated. Verify exact complete
                # persisted fixture and unchanged ACLs independently of JS.
                for payload,want in zip(fixtures.appwrite_rows(table,manifest,mapping),
                                       dataset.rows(table,manifest["post_count"],manifest["seed"])):
                    saved=ok(client,"GET",p+"/"+payload["rowId"],(200,),key=key)
                    check(match(saved,want) and sorted(saved.get("$permissions",[]))==sorted(payload["permissions"]),"post-Realtime row or ACL mismatch")
                    count+=1
                check(ok(client,"GET",p,(200,),key=key).get("total")==manifest["tables"][table]["rows"],"post-Realtime count mismatch")
            check(count==manifest["total_rows"],"post-Realtime fixture accounting mismatch")
            receipt["independently_restored_rows"]=count
        if storage:
            stage="native protected file diagnostic"
            import appwrite_storage
            import storage_repeat
            check(client.deadline-time.monotonic()>storage_repeat.CAP+5,"insufficient setup deadline for repeated storage")
            receipt["repeated_storage"]={}
            def storage_round(round_receipt,deadline):
                scoped=Client(client.port,client.project,min(client.deadline,deadline)-time.monotonic())
                appwrite_storage.probe(scoped,key,users[0]["id"],ordinary_tokens[0],ordinary_tokens[2],round_receipt)
            storage_repeat.run("appwrite",storage_round,receipt["repeated_storage"])
            receipt["storage"]=receipt["repeated_storage"]["rounds"][0]["receipt"]
        if pagination:
            stage="ordered tenant pagination"
            import query_pages
            check(client.deadline-time.monotonic()>60,"insufficient setup deadline for pagination")
            receipt["pagination"]={}
            query_pages.run("appwrite",f"http://127.0.0.1:{client.port}",manifest,
                            [ordinary_tokens[0],ordinary_tokens[2]],receipt["pagination"],appwrite_project=client.project)
        if pagination:
            stage="ordinary logical relationship traversal"
            import query_relations
            check(client.deadline-time.monotonic()>90,"insufficient setup deadline for relations")
            receipt["relations"]={}
            query_relations.run("appwrite",f"http://127.0.0.1:{client.port}",manifest,
                                [ordinary_tokens[0],ordinary_tokens[2]],receipt["relations"],appwrite_project=client.project)
        if auth_concurrency:
            stage="bounded ordinary authentication concurrency"
            import auth_load
            check(client.deadline-time.monotonic()>90,"insufficient setup deadline")
            receipt["auth_concurrency"]={}
            auth_load.run("appwrite",f"http://127.0.0.1:{client.port}",manifest,
                          {x["id"]:{"email":x["email"],"password":passwords[x["id"]]} for x in users},
                          receipt["auth_concurrency"],appwrite_project=client.project)
        if timed_fixture is not None:
            stage="actual stack timed read and query"
            import live_timed
            check(client.deadline-time.monotonic()>305,"insufficient setup deadline for timed read/query and ladder")
            receipt["timed"]={}
            live_timed.run("appwrite",f"http://127.0.0.1:{client.port}",timed_fixture,manifest,ordinary_tokens[0],
                           Path(timed_fixture).parent/"timed",receipt["timed"],appwrite_project=client.project)
        if medium_seed_only:
            for table in dataset.TABLES:
                stage=f"scan after {table}"
                receipt["persisted_after"][table]=scan_table(client,table,manifest,mapping,key)
            check(receipt["persisted_before"]==receipt["persisted_after"]==manifest["tables"],"medium fixture digest mismatch")
            receipt["native_fixture_content_verified"]=True
        receipt["status"]="DIAGNOSTIC_PASS"
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError,http.client.HTTPException) as exc:
        receipt["failed_stage"]=stage
        receipt["failure_reason"]=str(exc) if type(exc) is ValueError and str(exc).startswith(("GET request failed","POST request failed","PATCH request failed")) else type(exc).__name__
        raise
    finally:
        cleaned=0
        for cookie in sessions:
            try:
                code,_,_=client.request("DELETE","/v1/account/sessions/current",cookie=cookie)
                cleaned+=code==204
            except Exception:
                pass
        receipt["sessions_closed"]=cleaned
        if cleaned!=len(sessions):
            receipt["status"]="INCOMPLETE"


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--origin",required=True)
    p.add_argument("--compose-project",required=True)
    p.add_argument("--project",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--setup-seconds",type=int,default=300,choices=range(60,601),metavar="60..600")
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    receipt={"kind":"LIVE_APPWRITE_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,
             "release":RELEASE,"limitations":["read-only ACL","logical text references","operator-provisioned stack"]}
    out=None
    try:
        check(a.confirm_disposable,"disposable confirmation required")
        port=guard(a.origin,a.compose_project,a.project)
        key=os.environ.get("BENCH_APPWRITE_SETUP_KEY")
        check(bool(key),"scoped setup key required")
        out=Path(a.out)
        out.mkdir(mode=0o700,exist_ok=False)
        # Explicitly diagnostic-only 200-post fixture, not the small ranked profile.
        with patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":200}}):
            manifest=dataset.generate(out/"fixture")
            dataset.verify(out/"fixture")
        receipt["fixture"]=manifest
        seed(Client(port,a.project,a.setup_seconds),manifest,key,receipt)
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError,http.client.HTTPException):
        print("Appwrite diagnostic failed; inspect private receipt. No credentials printed.",file=sys.stderr)
    finally:
        if out is not None and out.is_dir() and "fixture" in receipt:
            with (out/"receipt.json").open("x",encoding="utf-8") as fp:
                json.dump(receipt,fp,indent=2,allow_nan=False)
    print(json.dumps({k:v for k,v in receipt.items() if k!="fixture"},indent=2))
    return 0 if receipt["status"]=="DIAGNOSTIC_PASS" else 2


if __name__=="__main__":
    raise SystemExit(main())
