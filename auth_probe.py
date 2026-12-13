#!/usr/bin/env python3
"""One-shot ordinary-user password login and authorized/denied read diagnostic."""
import argparse
import http.client
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit

import dataset
import read_bench


def request(origin, method, path, headers, body=None):
    u=urlsplit(origin)
    conn=http.client.HTTPConnection(u.hostname,u.port,timeout=5)
    start=time.monotonic()
    try:
        conn.request(method,path,body=json.dumps(body).encode() if body is not None else None,headers=headers)
        response=conn.getresponse()
        raw=response.read(2*1024*1024+1)
        if len(raw)>2*1024*1024:
            raise ValueError("oversized response")
        elapsed=(time.monotonic()-start)*1000
        # Never print response bodies or credentials, and never follow redirects.
        return response.status,json.loads(raw) if raw and response.status in (200,201) else None,elapsed
    finally:
        conn.close()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def matching(platform,body,expected):
    if platform=="supabase":
        if not isinstance(body,list) or len(body)!=1:
            return False
        body=body[0]
    return isinstance(body,dict) and all(k in body and type(body[k]) is type(v) and body[k]==v for k,v in expected.items())


def probe(platform,origin,manifest,tenant,owner,email,password,anon_key=None):
    check(platform in ("ruxbase","supabase"),"unsupported auth adapter")
    read_bench.target_origin(origin)
    check(type(tenant) is int and 0<=tenant<dataset.TENANTS and owner in (0,1),"invalid ordinary user")
    expected_user=next(r for r in dataset.rows("users",manifest["post_count"],manifest["seed"]) if r["id"]==dataset.record_id("u",tenant*2+owner))
    check(email==expected_user["email"] and isinstance(password,str) and 1<=len(password)<=4096,"canonical email or password missing")
    plan=read_bench.plan(platform,origin,manifest,tenant,10,10)
    own=next(r for r in plan["records"] if r["expected"]["author_id"]==expected_user["id"])
    headers={"Content-Type":"application/json","Accept":"application/json"}
    if platform=="supabase":
        check(isinstance(anon_key,str) and 1<=len(anon_key)<=8192 and not re.search(r"[\r\n]",anon_key),"anon key missing")
        headers.update(apikey=anon_key,Authorization="Bearer "+anon_key)
        path="/auth/v1/token?grant_type=password"
        body={"email":email,"password":password}
    else:
        path="/api/collections/bench_users/auth-with-password"
        body={"identity":email,"password":password}
    status,result,login_ms=request(origin,"POST",path,headers,body)
    check(status==200 and isinstance(result,dict),"login failed")
    identity=result.get("user" if platform=="supabase" else "record",{})
    token=result.get("access_token" if platform=="supabase" else "token")
    check(isinstance(token,str) and 1<=len(token)<=8192 and not re.search(r"[\r\n]",token),"invalid login token")
    auth=dict(headers,Authorization=("Bearer " if platform=="supabase" else "")+token)
    try:
        check(isinstance(identity,dict) and identity.get("email")==email,"login identity mismatch")
        if platform=="ruxbase":
            check(identity.get("id")==expected_user["id"] and identity.get("collectionName")=="bench_users","ordinary identity mismatch")
        status,row,read_ms=request(origin,"GET",own["path"],auth)
        check(status==200 and matching(platform,row,own["expected"]),"authorized read failed")
        status,row,_=request(origin,"GET",plan["foreign"]["path"],auth)
        check(status in (401,403,404) or (platform=="supabase" and status==200 and row==[]),"cross-tenant read not denied")
        status,row,_=request(origin,"GET",own["path"],headers)
        check(status in (401,403,404) or (platform=="supabase" and status==200 and row==[]),"anonymous read not denied")
    finally:
        if platform=="supabase":
            # Revoke the just-created refresh session, not other user sessions.
            status,_,_=request(origin,"POST","/auth/v1/logout?scope=local",auth)
            check(status in (200,204),"local session cleanup failed")
    return {"kind":"PASSWORD_LOGIN_DIAGNOSTIC","platform":platform,"status":"DIAGNOSTIC_PASS",
            "ranked_ready":False,"login_ms":login_ms,"authorized_read_ms":read_ms,
            "cross_tenant_denied":True,"anonymous_denied":True,
            "session_cleanup":"local refresh session revoked" if platform=="supabase" else "stateless token discarded; no revocation asserted"}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--platform",choices=("ruxbase","supabase"),required=True)
    p.add_argument("--origin",required=True)
    p.add_argument("--dataset",required=True)
    p.add_argument("--tenant",type=int,default=0)
    p.add_argument("--owner",type=int,choices=(0,1),default=0)
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    try:
        check(a.confirm_disposable,"explicit disposable confirmation required")
        result=probe(a.platform,a.origin,dataset.verify(a.dataset),a.tenant,a.owner,
                     os.environ.get("BENCH_USER_EMAIL"),os.environ.get("BENCH_USER_PASSWORD"),
                     os.environ.get("BENCH_SUPABASE_ANON_KEY"))
        print(json.dumps(result,indent=2,allow_nan=False))
        return 0
    except (ValueError,OSError,KeyError,TypeError,StopIteration,http.client.HTTPException):
        print("Authentication diagnostic failed; no credentials or response bodies emitted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
