#!/usr/bin/env python3
"""One-shot ordinary-user password login and authorized/denied read diagnostic."""
import argparse
import base64
import http.client
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit

import dataset
import read_bench


def request(origin, method, path, headers, body=None, *, raw_success=False):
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
        return response.status,(raw if raw_success else json.loads(raw)) if raw and response.status in (200,201) else None,elapsed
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
    if platform=="appwrite":
        from seed_appwrite import match
        return match(body,expected)
    if platform=="trailbase":
        if not isinstance(body,dict) or type(body.get("id")) is not int or body["id"]!=int(expected["id"][1:],16)+1:
            return False
        body=dict(body,id=body.get("logical_id"))
        if "published" in expected:
            if type(body.get("published")) not in (int,bool) or body["published"] not in (0,1):
                return False
            body["published"]=bool(body["published"])
    return isinstance(body,dict) and all(k in body and type(body[k]) is type(v) and body[k]==v for k,v in expected.items())


def valid_token(value):
    return isinstance(value,str) and 1<=len(value)<=8192 and not re.search(r"[\r\n]",value)


def trailbase_identity(token,email):
    # Claims are correlation evidence only. The real API validates the token
    # before authorizing the positive and negative data requests below.
    parts=token.split(".")
    check(len(parts)==3,"invalid TrailBase token shape")
    claims=json.loads(base64.urlsafe_b64decode(parts[1]+"="*(-len(parts[1])%4)))
    check(isinstance(claims,dict) and claims.get("email")==email and
          claims.get("admin",False) is False,"TrailBase ordinary identity mismatch")


def competitor_probe(platform,origin,expected_user,own,foreign,password,project,*,remote_admission=None):
    headers={"Content-Type":"application/json","Accept":"application/json"}
    start=time.monotonic()
    if platform=="appwrite":
        import seed_appwrite as app
        if remote_admission is None:
            check(urlsplit(origin).hostname=="127.0.0.1","Appwrite requires IPv4 loopback")
        check(isinstance(project,str) and bool(re.fullmatch(r"rbbench-[a-z0-9][a-z0-9-]{2,24}",project)),
              "disposable Appwrite project required")
        if remote_admission is None:
            client=app.Client(urlsplit(origin).port,project,35)
        else:
            from remote_features import OrdinaryAppwrite
            client=OrdinaryAppwrite(remote_admission,project)
        status,body,response_headers=client.request("POST","/v1/account/sessions/email",
            {"email":expected_user["email"],"password":password})
        login_ms=(time.monotonic()-start)*1000
        check(status==201,"ordinary password login failed")
        cookie=app.session_cookie(response_headers,project)
        try:
            check(isinstance(body,dict) and body.get("userId")==expected_user["id"],"session identity mismatch")
            identity=app.ok(client,"GET","/v1/account",(200,),cookie=cookie)
            check(identity.get("$id")==expected_user["id"] and identity.get("email")==expected_user["email"],"account identity mismatch")
            token=app.ok(client,"POST","/v1/account/jwts",(201,),{},cookie=cookie).get("jwt")
            check(valid_token(token),"invalid JWT")
            token_ready_ms=(time.monotonic()-start)*1000
            begin=time.monotonic()
            status,row,_=client.request("GET",own["path"],jwt=token)
            read_ms=(time.monotonic()-begin)*1000
            check(status==200 and matching(platform,row,own["expected"]),"authorized read failed")
            status,_,_=client.request("GET",foreign["path"],jwt=token)
            check(status in (401,403,404),"cross-tenant read not denied")
            status,_,_=client.request("GET",own["path"])
            check(status in (401,403,404),"anonymous read not denied")
        finally:
            status,_,_=client.request("DELETE","/v1/account/sessions/current",cookie=cookie)
            check(status==204,"local session cleanup failed")
        cleanup="created session deleted"
    else:
        status,body,login_ms=request(origin,"POST","/api/auth/v1/login",headers,
                                     {"email":expected_user["email"],"password":password})
        check(status==200 and isinstance(body,dict),"ordinary password login failed")
        refresh=body.get("refresh_token")
        check(refresh is None or valid_token(refresh),"invalid refresh token")
        try:
            token=body.get("auth_token")
            check(valid_token(token),"invalid login token")
            trailbase_identity(token,expected_user["email"])
            token_ready_ms=(time.monotonic()-start)*1000
            auth=dict(headers,Authorization="Bearer "+token)
            status,row,read_ms=request(origin,"GET",own["path"],auth)
            check(status==200 and matching(platform,row,own["expected"]),"authorized read failed")
            status,_,_=request(origin,"GET",foreign["path"],auth)
            check(status in (401,403,404),"cross-tenant read not denied")
            status,_,_=request(origin,"GET",own["path"],headers)
            check(status in (401,403,404),"anonymous read not denied")
        finally:
            if refresh is not None:
                # POST revokes only this refresh token; GET logout revokes all sessions.
                status,_,_=request(origin,"POST","/api/auth/v1/logout",headers,{"refresh_token":refresh})
                check(status==200,"local refresh session cleanup failed")
        cleanup="created refresh session revoked; access token discarded" if refresh else "no refresh issued; access token discarded"
    return {"kind":"PASSWORD_LOGIN_DIAGNOSTIC","platform":platform,"status":"DIAGNOSTIC_PASS",
            "ranked_ready":False,"login_ms":login_ms,"token_ready_ms":token_ready_ms,
            "authorized_read_ms":read_ms,"cross_tenant_denied":True,"anonymous_denied":True,
            "session_cleanup":cleanup}


def probe(platform,origin,manifest,tenant,owner,email,password,anon_key=None,appwrite_project=None,supabase_auth_origin=None,*,remote_admission=None):
    check(platform in read_bench.RANKED,"unsupported auth adapter")
    if remote_admission is None:
        read_bench.target_origin(origin)
    else:
        import remote_transport
        check(isinstance(remote_admission,remote_transport.Admission) and supabase_auth_origin is None,
              "explicit private admission and official gateway required")
        remote_admission.validate(origin)
    if supabase_auth_origin is not None:
        check(platform=="supabase","direct auth origin requires Supabase")
        read_bench.target_origin(supabase_auth_origin)
    check(type(tenant) is int and 0<=tenant<dataset.TENANTS and owner in (0,1),"invalid ordinary user")
    expected_user=next(r for r in dataset.rows("users",manifest["post_count"],manifest["seed"]) if r["id"]==dataset.record_id("u",tenant*2+owner))
    check(email==expected_user["email"] and isinstance(password,str) and 1<=len(password)<=4096,"canonical email or password missing")
    plan=read_bench.plan(platform,origin if remote_admission is None else "http://127.0.0.1:18090",manifest,tenant,10,10)
    own=next(r for r in plan["records"] if r["expected"]["author_id"]==expected_user["id"])
    if platform in ("appwrite","trailbase"):
        return competitor_probe(platform,origin,expected_user,own,plan["foreign"],password,appwrite_project,
                                remote_admission=remote_admission)
    headers={"Content-Type":"application/json","Accept":"application/json"}
    if platform=="supabase":
        check(isinstance(anon_key,str) and 1<=len(anon_key)<=8192 and not re.search(r"[\r\n]",anon_key),"anon key missing")
        headers.update(apikey=anon_key,Authorization="Bearer "+anon_key)
        path="/auth/v1/token?grant_type=password"
        body={"email":email,"password":password}
    else:
        path="/api/collections/bench_users/auth-with-password"
        body={"identity":email,"password":password}
    auth_origin=supabase_auth_origin or origin
    auth_path=path.removeprefix("/auth/v1") if supabase_auth_origin else path
    started=time.monotonic()
    status,result,login_ms=request(auth_origin,"POST",auth_path,headers,body)
    token_ready_ms=(time.monotonic()-started)*1000
    check(status==200 and isinstance(result,dict),"login failed")
    identity=result.get("user" if platform=="supabase" else "record",{})
    token=result.get("access_token" if platform=="supabase" else "token")
    check(isinstance(token,str) and 1<=len(token)<=8192 and not re.search(r"[\r\n]",token),"invalid login token")
    auth=dict(headers,Authorization=("Bearer " if platform=="supabase" else "")+token)
    own_path=own["path"].removeprefix("/rest/v1") if supabase_auth_origin else own["path"]
    foreign_path=plan["foreign"]["path"].removeprefix("/rest/v1") if supabase_auth_origin else plan["foreign"]["path"]
    try:
        check(isinstance(identity,dict) and identity.get("email")==email,"login identity mismatch")
        if platform=="ruxbase":
            check(identity.get("id")==expected_user["id"] and identity.get("collectionName")=="bench_users","ordinary identity mismatch")
        status,row,read_ms=request(origin,"GET",own_path,auth)
        check(status==200 and matching(platform,row,own["expected"]),"authorized read failed")
        status,row,_=request(origin,"GET",foreign_path,auth)
        check(status in (401,403,404) or (platform=="supabase" and status==200 and row==[]),"cross-tenant read not denied")
        status,row,_=request(origin,"GET",own_path,headers)
        check(status in (401,403,404) or (platform=="supabase" and status==200 and row==[]),"anonymous read not denied")
    finally:
        if platform=="supabase":
            # Revoke the just-created refresh session, not other user sessions.
            status,_,_=request(auth_origin,"POST",("/logout" if supabase_auth_origin else "/auth/v1/logout")+"?scope=local",auth)
            check(status in (200,204),"local session cleanup failed")
    return {"kind":"PASSWORD_LOGIN_DIAGNOSTIC","platform":platform,"status":"DIAGNOSTIC_PASS",
            "ranked_ready":False,"login_ms":login_ms,"token_ready_ms":token_ready_ms,"authorized_read_ms":read_ms,
            "cross_tenant_denied":True,"anonymous_denied":True,
            "session_cleanup":"local refresh session revoked" if platform=="supabase" else "stateless token discarded; no revocation asserted"}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--platform",choices=read_bench.RANKED,required=True)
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
                     os.environ.get("BENCH_SUPABASE_ANON_KEY"),os.environ.get("BENCH_APPWRITE_PROJECT"))
        print(json.dumps(result,indent=2,allow_nan=False))
        return 0
    except (ValueError,OSError,KeyError,TypeError,StopIteration,http.client.HTTPException):
        print("Authentication diagnostic failed; no credentials or response bodies emitted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
