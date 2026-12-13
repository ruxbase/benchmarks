"""Common ordered offset pagination diagnostic on ordinary tenant APIs."""
import json
import os
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import auth_probe
import dataset
import read_bench

CAP=60
PAGE_SIZE=1


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def page_path(platform,threshold,offset):
    require(type(threshold) is int and threshold in (0,250000) and
            type(offset) is int and 0<=offset<=10000,"invalid page bounds")
    base=read_bench.query_path(platform,threshold,PAGE_SIZE)
    split=urlsplit(base)
    params=parse_qsl(split.query,keep_blank_values=True)
    if platform=="ruxbase":
        params=[(k,str(offset+1) if k=="page" else v) for k,v in params]
    elif platform=="appwrite":
        params.append(("queries[4]",json.dumps({"method":"offset","values":[offset]},separators=(",",":"))))
    elif platform in ("supabase","trailbase"):
        params.append(("offset",str(offset)))
    else:
        raise ValueError("unsupported platform")
    return split.path+"?"+urlencode(params)


def records(platform,body):
    if platform=="supabase":
        rows=body
    else:
        require(isinstance(body,dict),"invalid list envelope")
        rows=body.get({"ruxbase":"items","appwrite":"rows","trailbase":"records"}[platform])
    require(isinstance(rows,list),"invalid page rows")
    return rows


def matches(platform,body,expected):
    actual=records(platform,body)
    return len(actual)==len(expected) and all(
        auth_probe.matching(platform,[row] if platform=="supabase" else row,want)
        for row,want in zip(actual,expected))


def run(platform,origin,manifest,tokens,evidence,*,anon_key=None,appwrite_project=None,direct_rest=False):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    read_bench.target_origin(origin)
    require(platform in read_bench.RANKED and len(tokens)==2 and tokens[0]!=tokens[1] and
            all(auth_probe.valid_token(token) for token in tokens),"two ordinary tenant tokens required")
    require(not direct_rest or platform=="supabase","direct REST only for Supabase")
    headers={"Accept":"application/json"}
    if platform=="supabase":
        require(auth_probe.valid_token(anon_key) and anon_key not in tokens,"anonymous key required")
        headers.update(apikey=anon_key,Authorization="Bearer "+anon_key)
    if platform=="appwrite":
        require(appwrite_project=="rbbench-appwrite-ci","disposable project required")
        headers["X-Appwrite-Project"]=appwrite_project
    evidence.update(kind="ORDERED_PAGINATION_DIAGNOSTIC",platform=platform,status="INCOMPLETE",
                    ranked_ready=False,cap_seconds=CAP,page_size=PAGE_SIZE,tenant_count=2,
                    query_contract="n >= threshold, ascending n then logical identity, offset",
                    topology="direct_rest" if direct_rest else "native_api",
                    checked_pages=0,empty_pages=0,anonymous_denied=0,checks=[])
    start=time.monotonic()
    def get(path,token):
        require(time.monotonic()-start<CAP-5,"pagination deadline exceeded")
        auth=dict(headers)
        if token:
            if platform=="appwrite":
                auth["X-Appwrite-JWT"]=token
            else:
                auth["Authorization"]=("" if platform=="ruxbase" else "Bearer ")+token
        if direct_rest:
            path=path.removeprefix("/rest/v1")
        return auth_probe.request(origin,"GET",path,auth)
    try:
        for tenant,token in enumerate(tokens):
            rows=sorted((row for row in dataset.rows("posts",manifest["post_count"],manifest["seed"])
                         if row["tenant_id"]==dataset.record_id("t",tenant)),key=lambda x:(x["n"],x["id"]))
            require(len(rows)>=2,"insufficient tenant fixture")
            for threshold in (0,250000):
                selected=[row for row in rows if row["n"]>=threshold]
                offsets=sorted({0,1,max(0,len(selected)-1),len(selected),len(selected)+1})
                for offset in offsets:
                    want=selected[offset:offset+PAGE_SIZE]
                    path=page_path(platform,threshold,offset)
                    receipt={"tenant_slot":tenant,"threshold":threshold,"offset":offset,"expected_rows":len(want),"status":"FAIL"}
                    evidence["checks"].append(receipt)
                    status,body,ms=get(path,token)
                    receipt["http_status"]=status
                    require(status==200 and matches(platform,body,want),"ordered page mismatch")
                    receipt.update(status="PASS",latency_ms=ms)
                    evidence["checked_pages"]+=1
                    evidence["empty_pages"]+=int(not want)
        # List policies may hide all rows with HTTP 200 rather than return 403.
        for offset in (0,1):
            status,body,_=get(page_path(platform,0,offset),None)
            require(status in (401,403,404) or (status==200 and matches(platform,body,[])),
                    "anonymous page exposed")
            evidence["anonymous_denied"]+=1
        require(time.monotonic()-start<=CAP,"pagination deadline exceeded")
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        evidence["elapsed_seconds"]=time.monotonic()-start
    return evidence
