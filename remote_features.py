#!/usr/bin/env python3
"""Operator-only B04 auth, bounded SSE and protected-download diagnostics."""
import argparse
import hashlib
import http.client
import itertools
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from urllib.parse import quote,urlencode,urlsplit

import auth_load
import auth_probe
import dataset
import fixture_admission
import read_bench
import remote_transport as transport
import seed_ruxbase
import vps_envelope as v

DATA=hashlib.sha256(b"ruxbase-benchmark-storage-v1").digest()*2048
DENIED=(401,403,404)


def need(ok,msg):
    if not ok: raise ValueError(msg)


def private_json(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid()
             and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1,"private credential file required")
        raw=f.read(262145)
        need(len(raw)<=262144,"oversized credential file")
    value=json.loads(raw)
    need(isinstance(value,dict),"invalid credential file")
    return value


def http_call(admission,method,path,headers,body=None,*,timeout=5):
    need(isinstance(admission,transport.Admission),"explicit private admission required")
    need(path.startswith("/") and not path.startswith("//") and "\r" not in path and "\n" not in path,
         "invalid native path")
    u=urlsplit(admission.origin)
    conn=http.client.HTTPConnection(u.hostname,u.port,timeout=timeout)
    start=time.monotonic()
    try:
        conn.request(method,path,body=body,headers=headers)
        response=conn.getresponse()
        raw=response.read(2097153)
        need(len(raw)<=2097152,"oversized response")
        return response.status,raw,response.getheaders(),(time.monotonic()-start)*1000
    finally:
        conn.close()


class OrdinaryAppwrite:
    def __init__(self,admission,project):
        need(isinstance(admission,transport.Admission) and
             re.fullmatch(r"rbbench-[a-z0-9][a-z0-9-]{2,24}",project or ""),"invalid Appwrite project")
        self.admission,self.project=admission,project
        self.deadline=time.monotonic()+35

    def request(self,method,path,body=None,*,key=None,jwt=None,cookie=None):
        need(key is None and not (jwt and cookie),"only ordinary credentials allowed")
        need((method,path) in (("POST","/v1/account/sessions/email"),("GET","/v1/account"),
                              ("POST","/v1/account/jwts"),("DELETE","/v1/account/sessions/current"))
             or (method=="GET" and re.fullmatch(r"/v1/tablesdb/bench/tables/bench_posts/rows/p[0-9a-f]{14}",path)),
             "unapproved ordinary auth route")
        remaining=self.deadline-time.monotonic()
        need(remaining>0,"auth deadline expired")
        headers={"Content-Type":"application/json","Accept":"application/json",
                 "X-Appwrite-Project":self.project,"Origin":"http://localhost"}
        for name,value in (("X-Appwrite-JWT",jwt),("Cookie",cookie)):
            if value is not None:
                need(auth_probe.valid_token(value),"invalid ordinary credential")
                headers[name]=value
        status,raw,reply,_=http_call(self.admission,method,path,headers,
                      json.dumps(body).encode() if body is not None else None,timeout=min(10,remaining))
        need(time.monotonic()<=self.deadline,"auth deadline expired")
        return status,json.loads(raw) if raw and status in (200,201,202) else None,reply


def headers_for(platform,actors,token):
    headers={"Content-Type":"application/json","Accept":"*/*"}
    if platform=="supabase":
        headers.update(apikey=actors["anon"],Authorization="Bearer "+(token or actors["anon"]))
    elif platform=="appwrite":
        headers["X-Appwrite-Project"]=actors["project"]
        if token: headers["X-Appwrite-JWT"]=token
    elif token:
        headers["Authorization"]=token if platform=="ruxbase" else "Bearer "+token
    return headers


def actors_for(platform,secret,mode):
    names={"owner","foreign"}
    if platform in ("supabase","trailbase"): names.add("peer")
    if platform=="supabase": names.add("anon")
    if platform=="appwrite": names.add("project")
    need(set(secret)==names,"unexpected credential fields")
    for key,value in secret.items():
        need(auth_probe.valid_token(value),"invalid ordinary credential")
        if key=="project":
            need(re.fullmatch(r"rbbench-[a-z0-9][a-z0-9-]{2,24}",value),"invalid Appwrite project")
    need(len(set(secret.values()))==len(secret),"distinct actor credentials required")
    return secret


def actor_checks(platform,admission,manifest,actors):
    rows=list(itertools.islice(dataset.rows("posts",manifest["post_count"],manifest["seed"]),2))
    need(len(rows)==2 and rows[0]["tenant_id"]!=rows[1]["tenant_id"],"canonical tenant rows required")
    for i,name in enumerate(("owner","foreign")):
        own,other=rows[i],rows[1-i]
        for row,allowed in ((own,True),(other,False)):
            status,raw,_,_=http_call(admission,"GET",read_bench.record_path(platform,row),
                                     headers_for(platform,actors,actors[name]))
            if allowed:
                need(status==200 and auth_probe.matching(platform,json.loads(raw),row),"ordinary read mismatch")
            else:
                need(status in DENIED or (platform=="supabase" and status==200 and json.loads(raw)==[]),
                     "cross-tenant access not denied")
    if "peer" in actors:
        for row,allowed in ((rows[0],True),(rows[1],False)):
            status,raw,_,_=http_call(admission,"GET",read_bench.record_path(platform,row),
                                     headers_for(platform,actors,actors["peer"]))
            need((status==200 and auth_probe.matching(platform,json.loads(raw),row)) if allowed else
                 (status in DENIED or (platform=="supabase" and status==200 and json.loads(raw)==[])),
                 "peer read or isolation mismatch")
    status,raw,_,_=http_call(admission,"GET",read_bench.record_path(platform,rows[0]),
                             headers_for(platform,actors,None))
    need(status in DENIED or (platform=="supabase" and status==200 and json.loads(raw)==[]),
         "anonymous access not denied")
    return rows


def realtime(platform,admission,manifest,actors,evidence):
    need(platform in ("ruxbase","trailbase","supabase") and admission.allow_mutations is True,
         "remote SSE requires supported platform and explicit mutation opt-in")
    evidence.update(status="INCOMPLETE",fixture_reuse="DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED")
    rows=actor_checks(platform,admission,manifest,actors)
    def send(method,path,token,body=None):
        status,raw,_,_=http_call(admission,method,path,headers_for(platform,actors,token),
                                json.dumps(body).encode() if body is not None else None)
        return status,json.loads(raw) if raw and status==200 and method!="PATCH" else (
            json.loads(raw) if raw and status==200 and platform=="ruxbase" else None)
    if platform=="ruxbase":
        import live_features
        class Client:
            def request(self,method,path,token=None,body=None):
                return send(method,path,token,body)
        evidence.update(live_features.realtime(admission.args.port,Client(),actors["owner"],actors["foreign"],
                                               manifest,remote_admission=admission))
        evidence["anonymous_subscription_contract"]="NOT_TESTED"
        evidence["subscriber_identity"]="two connections of same tenant A user, one tenant B user"
    elif platform=="trailbase":
        import trailbase_realtime
        trailbase_realtime.run(admission.args.port,send,rows,actors["owner"],actors["peer"],actors["foreign"],
                               evidence,remote_admission=admission)
        need(evidence["forbidden_subscriptions_denied"]==2 and evidence["sequence_gaps"]==0
             and evidence["cleanup_failures"]==[],"incomplete native SSE evidence")
        evidence["anonymous_subscription_contract"]="subscription_denied"
        evidence["subscriber_identity"]="three distinct ordinary users"
    else:
        admission.validate(admission.origin)
        env={k:v for k,v in os.environ.items() if k in ("PATH","HOME","SYSTEMROOT","TMPDIR")}
        payload={"rows":rows,"tokens":[actors["owner"],actors["peer"],actors["foreign"]],"anon":actors["anon"],
                 "topology":"private_official_envoy_gateway","remote_origin":admission.origin}
        proc=subprocess.run(["node",str(Path(__file__).resolve().parent/"workloads/supabase-realtime.mjs")],
                            input=json.dumps(payload),text=True,capture_output=True,timeout=55,check=False,env=env)
        need(len(proc.stdout)<65536,"oversized WebSocket receipt")
        raw=json.loads(proc.stdout)
        # Keep only the existing sanitized contract, never raw subprocess output.
        fields=("status","topology","acknowledged_mutations","expected_pairs","received_pairs","missing","duplicates",
                "unexpected","restored_posts","frames_by_subscriber","ready_subscribers","ready_anonymous_observer",
                "restore_expected_pairs","restore_received_frames","restore_received_pairs","closed_subscribers",
                "stream_failures","request_start_to_receive_ms")
        evidence.update({k:raw[k] for k in fields if k in raw and k!="status"})
        need(proc.returncode==0 and raw.get("status")=="DIAGNOSTIC_PASS"
             and raw.get("topology")=="private_official_envoy_gateway"
             and raw.get("stream_failures")==[],"remote WebSocket incomplete")
        for key,want in (("ready_subscribers",3),("ready_anonymous_observer",1),
                         ("restore_expected_pairs",3),("restore_received_frames",3),
                         ("restore_received_pairs",3),("closed_subscribers",4)):
            need(type(raw.get(key)) is int and raw[key]==want,"remote WebSocket restore/close mismatch")
        evidence["anonymous_subscription_contract"]="subscribed_observer"
        evidence["subscriber_identity"]="three distinct ordinary users"
    for k,want in (("acknowledged_mutations",4),("expected_pairs",6),("received_pairs",6),
                   ("missing",0),("duplicates",0),("unexpected",0),("restored_posts",2)):
        need(type(evidence.get(k)) is int and evidence[k]==want,"SSE round accounting mismatch")
    need(evidence["frames_by_subscriber"]==({"A1":2,"A2":2,"B1":2,"anon":0} if platform=="supabase" else {"A1":2,"A2":2,"B1":2}),"subscriber mismatch")
    evidence["status"]="INCOMPLETE"
    actor_checks(platform,admission,manifest,actors)
    evidence.update(status="DIAGNOSTIC_PASS",round_count=1,producer="ordinary_owner",reconnect_replay_contract="NOT_TESTED",
                    fixture_reuse="DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED")


def storage_path(platform,item):
    if platform=="supabase":
        need(set(item)=={"file_id"} and re.fullmatch(r"f[0-9a-f]{14}\.bin",item["file_id"]),"invalid synthetic object")
        return "/storage/v1/object/authenticated/bench-protected/"+dataset.record_id("t",0)+"/"+item["file_id"]
    if platform=="appwrite":
        need(set(item)=={"file_id"} and re.fullmatch(r"f[0-9a-f]{14}",item["file_id"]),"invalid synthetic file")
        return "/v1/storage/buckets/bench-protected/files/"+item["file_id"]+"/download"
    if platform=="trailbase":
        need(set(item)=={"record_id"} and re.fullmatch(r"[1-9][0-9]{0,15}",item["record_id"]),"invalid record id")
        return "/api/records/v1/bench_files/"+item["record_id"]+"/file/payload"
    raise ValueError("unsupported storage route")


def storage_download(platform,admission,manifest,actors,item,evidence):
    actor_checks(platform,admission,manifest,actors)
    if platform=="ruxbase":
        need(set(item)=={"record_id"} and re.fullmatch(r"x[0-9a-f]{14}",item["record_id"]),"invalid object id")
        status,raw,_,_=http_call(admission,"GET","/api/collections/bench_objects/records/"+item["record_id"],
                                 headers_for(platform,actors,actors["owner"]))
        need(status==200,"object not found")
        row=json.loads(raw)
        need(row.get("id")==item["record_id"] and row.get("tenant_id")==dataset.record_id("t",0)
             and row.get("author_id")==dataset.record_id("u",0) and row.get("collectionName")=="bench_objects"
             and re.fullmatch(r"[A-Za-z0-9_]{1,64}",row.get("collectionId",""))
             and re.fullmatch(r"[A-Za-z0-9_.-]{1,255}",row.get("payload",""))
             and row["payload"] not in (".",".."),"invalid native object identity")
        path="/api/files/"+quote(row["collectionId"],safe="")+"/"+row["id"]+"/"+quote(row["payload"],safe="")
        def get(actor):
            suffix=""
            if actor:
                status,raw,_,_=http_call(admission,"POST","/api/files/token",headers_for(platform,actors,actor))
                need(status==200,"file token creation failed")
                tok=json.loads(raw)["token"]
                need(auth_probe.valid_token(tok),"invalid protected file token")
                suffix="?"+urlencode({"token":tok})
            return http_call(admission,"GET",path+suffix,{"Accept":"*/*"})
    else:
        path=storage_path(platform,item)
        def get(actor):
            return http_call(admission,"GET",path,headers_for(platform,actors,actor))
    status,raw,_,ms=get(actors["owner"])
    need(status==200 and raw==DATA,"protected file bytes mismatch")
    evidence.update(download_verified=True,file_bytes=len(DATA),file_sha256=hashlib.sha256(DATA).hexdigest(),
                    owner_download_ms=ms,denied_downloads=0,storage_lifecycle="NOT_RUN",
                    scope="preprovisioned protected download only")
    if platform in ("supabase","trailbase"):
        status,raw,_,_=get(actors["peer"])
        need(status==200 and raw==DATA,"same-tenant download mismatch")
        evidence["peer_download_verified"]=True
    for token in (actors["foreign"],None):
        status,_,_,_=get(token)
        need(status in ((400,401,403,404) if platform=="supabase" else DENIED),"protected download not denied")
        evidence["denied_downloads"]+=1
    status,raw,_,_=get(actors["owner"])
    need(status==200 and raw==DATA,"post-probe protected bytes mismatch")
    actor_checks(platform,admission,manifest,actors)
    return get


def run(args,evidence):
    v.guard(args.confirm_disposable)
    need(args.confirm_trusted_private_network,"trusted private network required")
    admission=transport.Admission(args)
    need(admission.trial_id is not None,"unique trial id required")
    binding=admission.validate(admission.origin)
    manifest=dataset.verify(args.dataset)
    fixture_admission.scope(manifest)
    secret=private_json(args.credentials)
    evidence.update(platform=args.platform,mode=args.mode,fixture=manifest,remote_transport=binding)
    start=time.monotonic()
    wall_start=time.time_ns()//1000000
    try:
        if args.mode=="auth":
            need(set(secret)==({"users","anon"} if args.platform=="supabase" else
                              {"users","project"} if args.platform=="appwrite" else {"users"}),
                 "unexpected auth credential fields")
            users=secret["users"]
            need(isinstance(users,dict) and set(users)=={dataset.record_id("u",i*2) for i in range(8)}
                 and all(isinstance(x,dict) and set(x)=={"email","password"} for x in users.values()),
                 "eight exact ordinary accounts required")
            if args.platform=="supabase": need(auth_probe.valid_token(secret["anon"]),"anon key required")
            if args.platform=="appwrite": need(re.fullmatch(r"rbbench-[a-z0-9][a-z0-9-]{2,24}",secret["project"]),"project required")
            evidence["auth"]={}
            auth_load.run(args.platform,admission.origin,manifest,users,evidence["auth"],
                          anon_key=secret.get("anon"),appwrite_project=secret.get("project"),remote_admission=admission)
            need(evidence["auth"]["status"]=="DIAGNOSTIC_PASS" and evidence["auth"]["passed"]==8,"auth incomplete")
        else:
            if args.mode=="realtime":
                need(args.platform in ("ruxbase","trailbase","supabase") and args.allow_mutations,"unsupported remote Realtime scope")
                evidence["fixture_reuse"]="DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED"
                evidence["realtime"]={}
                realtime(args.platform,admission,manifest,actors_for(args.platform,secret,args.mode),evidence["realtime"])
            elif args.mode=="storage-lifecycle":
                import remote_storage
                need(args.allow_mutations and not args.storage_object,"explicit lifecycle mutation opt-in required")
                evidence["fixture_reuse"]="DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED"
                evidence["storage"]={}
                remote_storage.run(args.platform,admission,manifest,actors_for(args.platform,secret,args.mode),evidence["storage"])
                need(evidence["storage"]["status"]=="API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED","storage API incomplete")
            else:
                need(args.mode=="storage-download" and args.storage_object,"preprovisioned object required")
                evidence["storage"]={}
                storage_download(args.platform,admission,manifest,actors_for(args.platform,secret,args.mode),
                                 json.loads(args.storage_object),evidence["storage"])
        evidence["feature_window"]={"kind":"remote_feature_workflow_window","start_unix_ms":wall_start,
                                    "end_unix_ms":time.time_ns()//1000000}
        evidence["feature_monotonic_elapsed_ms"]=round((time.monotonic()-start)*1000)
        need(abs(evidence["feature_window"]["end_unix_ms"]-wall_start-evidence["feature_monotonic_elapsed_ms"])<=250,
             "generator wall clock discontinuity")
        need(admission.validate(admission.origin)==binding,"remote admission changed")
        evidence["private_route_rechecked"]=True
        need(time.monotonic()-start<=(90 if args.mode in ("auth","storage-lifecycle") else 60),"remote feature deadline exceeded")
        evidence["status"]="API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED" if args.mode=="storage-lifecycle" else "DIAGNOSTIC_PASS"
    finally:
        evidence["elapsed_seconds"]=time.monotonic()-start


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("local","peer","sut","generator","target-receipt","probe-receipt","key-file",
                 "dataset","credentials","trial-id","out"):
        p.add_argument("--"+name,required=True)
    p.add_argument("--port",type=int,required=True)
    p.add_argument("--platform",choices=read_bench.RANKED,required=True)
    p.add_argument("--mode",choices=("auth","realtime","storage-download","storage-lifecycle"),required=True)
    p.add_argument("--storage-object")
    p.add_argument("--allow-mutations",action="store_true")
    p.add_argument("--confirm-disposable",action="store_true")
    p.add_argument("--confirm-trusted-private-network",action="store_true")
    p.set_defaults(hosted=False)
    args=p.parse_args()
    evidence={"kind":"PRIVATE_REMOTE_FEATURE_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,
              "competitive_admission":"NOT_ESTABLISHED"}
    try:
        need(not Path(args.out).resolve().is_relative_to(v.ROOT) and not Path(args.out).exists(),
             "new output outside checkout required")
        run(args,evidence)
        v.private_write(args.out,json.dumps(evidence,indent=2,allow_nan=False)+"\n")
        return 0
    except (ValueError,OSError,TypeError,KeyError,AttributeError,RuntimeError,StopIteration,
            seed_ruxbase.SeedError,http.client.HTTPException,subprocess.SubprocessError) as exc:
        evidence.update(status="INCOMPLETE",failure_class=type(exc).__name__)
        try:
            if not Path(args.out).resolve().is_relative_to(v.ROOT):
                v.private_write(args.out,json.dumps(evidence,indent=2,allow_nan=False)+"\n")
        except OSError: pass
        print("Remote feature diagnostic incomplete; no credentials emitted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
