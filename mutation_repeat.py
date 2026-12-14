"""Repeated ordinary mutation diagnostics; no throughput or competitive claim."""
import math
import os
import time

import auth_probe
import crud_records
import dataset
import read_bench

ROUNDS=4
CRUD_CAP=120
MIXED_CAP=60
DENIALS=(400,401,403,404,405,409,422)


import aligned_native

def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def actors(platform,origin,tokens,anon_key):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    require(platform in crud_records.SUPPORTED and len(tokens)==3 and len(set(tokens))==3 and
            all(auth_probe.valid_token(x) for x in tokens),"ordinary owner/peer/foreign tokens required")
    read_bench.target_origin(origin)
    if platform=="supabase":
        require(auth_probe.valid_token(anon_key) and anon_key not in tokens,"anonymous key required")


@aligned_native.workflow("B01")
def repeat_crud(platform,origin,tokens,scan,evidence,*,anon_key=None,gateway=False):
    actors(platform,origin,tokens,anon_key)
    start=time.monotonic()
    deadline=start+CRUD_CAP
    require(not gateway or platform=="supabase","gateway requires Supabase")
    evidence.update(kind="REPEATED_CREATE_READ_DELETE_DIAGNOSTIC",platform=platform,status="INCOMPLETE",
                    ranked_ready=False,topology="official_envoy_gateway" if gateway else ("direct_rest" if platform=="supabase" else "native_api"),
                    cap_seconds=CRUD_CAP,rounds=[{"round":i+1,"status":"NOT_RUN"} for i in range(ROUNDS)],
                    completed_rounds=0,cleanup="NOT_VERIFIED")
    seen=set()
    try:
        for cycle in evidence["rounds"]:
            require(time.monotonic()<deadline-10,"insufficient CRUD budget")
            cycle["status"]="INCOMPLETE"
            crud_records.run(platform,origin,tokens,scan,cycle,anon_key=anon_key,deadline=deadline,**({"gateway":True} if gateway else {}))
            require(cycle["status"]=="DIAGNOSTIC_PASS" and cycle["cleanup"]=="PASS" and
                    tuple(cycle[k] for k in ("created","read_verified","deleted","create_denied","read_denied","delete_denied"))==(1,2,1,4,2,3),
                    "incomplete lifecycle evidence")
            ident=cycle["synthetic_record_id"]
            require(ident not in seen,"reused synthetic row identity")
            seen.add(ident)
            evidence["completed_rounds"]+=1
        require(evidence["completed_rounds"]==ROUNDS and time.monotonic()<=deadline,"repeated lifecycle incomplete")
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        evidence["cleanup"]="PASS" if scan()==[] else "FAIL"
        evidence["elapsed_seconds"]=time.monotonic()-start
        if evidence["cleanup"]!="PASS" or evidence["elapsed_seconds"]>CRUD_CAP:
            evidence["status"]="INCOMPLETE"
    require(evidence["status"]=="DIAGNOSTIC_PASS","repeated lifecycle incomplete")
    return evidence


def mixed(platform,origin,manifest,tokens,evidence,*,anon_key=None):
    """Fixed serial 4 reads/1 update per round, then untimed verification/restore.

    Reuse exactly the same first two tenant posts as tiny CI allows. This
    intentionally is not the distinct-record constant-arrival-rate k6 mix.
    """
    actors(platform,origin,tokens,anon_key)
    require(manifest["post_count"]>=200,"two posts per tenant required")
    owner,peer,foreign=tokens
    posts={r["id"]:r for r in dataset.rows("posts",manifest["post_count"],manifest["seed"])
           if r["id"] in {dataset.record_id("p",i) for i in (0,1,dataset.TENANTS)}}
    target,other,readrow=[posts[dataset.record_id("p",i)] for i in (0,1,dataset.TENANTS)]
    require(target["author_id"]==dataset.record_id("u",0) and readrow["author_id"]==dataset.record_id("u",1)
            and target["tenant_id"]==readrow["tenant_id"]!=other["tenant_id"],"wrong mixed fixture")
    start=time.monotonic()
    deadline=start+MIXED_CAP
    evidence.update(kind="SERIAL_MIXED_MUTATION_DIAGNOSTIC",platform=platform,status="INCOMPLETE",ranked_ready=False,
                    cap_seconds=MIXED_CAP,topology="direct_rest" if platform=="supabase" else "native_api",
                    write_percent=20,arrival_model="serial_fixed_rounds",distinct_update_rows=1,
                    response_contract=read_bench.MIXED_RESPONSE[platform],
                    completed_rounds=0,measured_reads=0,measured_updates=0,
                    rounds=[{"round":i+1,"status":"NOT_RUN"} for i in range(ROUNDS)],
                    cleanup="NOT_VERIFIED")
    def call(method,row,token,body=None):
        require(time.monotonic()<deadline-5,"mixed deadline exceeded")
        path=read_bench.record_path(platform,row)
        headers={"Accept":"application/json","Content-Type":"application/json"}
        if platform=="supabase":
            headers.update(apikey=anon_key,Authorization="Bearer "+anon_key,Prefer="return=representation")
            path=path.removeprefix("/rest/v1")
        if token:
            headers["Authorization"]=("" if platform=="ruxbase" else "Bearer ")+token
        if platform=="trailbase" and method=="PATCH":
            return auth_probe.request(origin,method,path,headers,body,raw_success=True)
        return auth_probe.request(origin,method,path,headers,body)
    def match(row,token):
        status,body,ms=call("GET",row,token)
        require(status==200 and auth_probe.matching(platform,body,row),"mixed readback mismatch")
        return ms
    def deny(row,token):
        status,body,_=call("GET",row,token)
        require(status in (401,403,404) or (platform=="supabase" and status==200 and body==[]),"mixed access denial failed")
    def update(row):
        status,body,ms=call("PATCH",target,owner,{"title":row["title"]})
        require(status==200 and (body is None if platform=="trailbase" else auth_probe.matching(platform,body,row)),
                "mixed update acknowledgement mismatch")
        require(type(ms) in (int,float) and math.isfinite(ms) and ms>=0,"invalid latency")
        return ms
    def baseline():
        match(target,owner)
        match(target,peer)
        match(readrow,owner)
        match(other,foreign)
        deny(other,owner)
        deny(target,foreign)
        deny(target,None)
    baseline()
    try:
        for cycle in evidence["rounds"]:
            require(time.monotonic()<deadline-10,"insufficient mixed budget")
            cycle.update(status="INCOMPLETE",reads_ms=[],persisted=False,restored=False)
            changed=dict(target,title="Bench serial mixed update "+str(cycle["round"]))
            require(changed["title"]!=target["title"],"non-changing mutation")
            for _ in range(4):
                ms=match(readrow,owner)
                require(type(ms) in (int,float) and math.isfinite(ms) and ms>=0,"invalid latency")
                cycle["reads_ms"].append(ms)
                evidence["measured_reads"]+=1
            try:
                cycle["update_ms"]=update(changed)
                evidence["measured_updates"]+=1
                match(changed,owner)
                match(changed,peer)
                cycle["persisted"]=True
            finally:
                # An unexpected response may still have committed. Restore only
                # the exact expected changed record, never unrelated contents.
                status,body,_=call("GET",target,owner)
                require(status==200,"mixed recovery read failed")
                if auth_probe.matching(platform,body,changed):
                    update(target)
                else:
                    require(auth_probe.matching(platform,body,target),"unexpected mutation state")
                match(target,owner)
                match(target,peer)
                cycle["restored"]=True
            require(cycle["persisted"] and cycle["restored"],"mixed round incomplete")
            cycle["status"]="PASS"
            evidence["completed_rounds"]+=1
        baseline()
        evidence["cleanup"]="PASS"
        require(evidence["measured_reads"]==ROUNDS*4 and evidence["measured_updates"]==ROUNDS and
                evidence["completed_rounds"]==ROUNDS and time.monotonic()<=deadline,"mixed accounting incomplete")
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        evidence["elapsed_seconds"]=time.monotonic()-start
        if evidence["elapsed_seconds"]>MIXED_CAP:
            evidence["status"]="INCOMPLETE"
    return evidence
