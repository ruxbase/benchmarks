"""Common logical relationship traversal: comment -> post -> category.

No server-side join/expand equivalence claimed. Each link uses a native
ordinary-user point GET; graph equality and denied cross-tenant access are
checked independently against the deterministic fixture.
"""
import os
import re
import time
from urllib.parse import urlencode

import auth_probe
import dataset
import read_bench

CAP=90
TABLES={"comments":"c","posts":"p","categories":"g"}


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def path_for(platform,table,logical,fields):
    require(table in TABLES and isinstance(logical,str) and
            re.fullmatch(TABLES[table]+r"[0-9a-f]{14}",logical),"invalid relationship identity")
    name="bench_"+table
    if platform=="ruxbase":
        return "/api/collections/"+name+"/records/"+logical
    if platform=="supabase":
        return "/rest/v1/"+name+"?"+urlencode({"id":"eq."+logical,"select":",".join(fields)})
    if platform=="appwrite":
        return "/v1/tablesdb/bench/tables/"+name+"/rows/"+logical
    if platform=="trailbase":
        return "/api/records/v1/"+name+"/"+str(int(logical[1:],16)+1)
    raise ValueError("unsupported platform")


def canonical(platform,body,want):
    require(auth_probe.matching(platform,body,want),"relationship record mismatch")
    row=body[0] if platform=="supabase" else body
    result={k:row[k] for k in want if k!="id"}
    result["id"]=row["$id"] if platform=="appwrite" else row["logical_id"] if platform=="trailbase" else row["id"]
    if platform=="trailbase" and "published" in result:
        result["published"]=bool(result["published"])
    return result


def run(platform,origin,manifest,tokens,evidence,*,anon_key=None,appwrite_project=None,direct_rest=False):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    read_bench.target_origin(origin)
    require(platform in read_bench.RANKED and len(tokens)==2 and tokens[0]!=tokens[1] and
            all(auth_probe.valid_token(x) for x in tokens),"two ordinary tenant tokens required")
    require(not direct_rest or platform=="supabase","direct REST only for Supabase")
    headers={"Accept":"application/json"}
    if platform=="supabase":
        require(auth_probe.valid_token(anon_key) and anon_key not in tokens,"anonymous key required")
        headers.update(apikey=anon_key,Authorization="Bearer "+anon_key)
    elif platform=="appwrite":
        require(appwrite_project=="rbbench-appwrite-ci","disposable project required")
        headers["X-Appwrite-Project"]=appwrite_project
    require(manifest["post_count"]>=2*dataset.TENANTS,"two records per tenant required")
    # Collect exactly two deterministic graphs per tenant. Categories may be
    # shared, but no link is inferred from a successful unrelated request.
    selected={table:{} for table in TABLES}
    wanted_posts={dataset.record_id("p",t+b*dataset.TENANTS) for t in (0,1) for b in (0,1)}
    wanted_comments={dataset.record_id("c",t+b*dataset.TENANTS) for t in (0,1) for b in (0,1)}
    for table,ids in (("posts",wanted_posts),("comments",wanted_comments)):
        selected[table]={r["id"]:r for r in dataset.rows(table,manifest["post_count"],manifest["seed"]) if r["id"] in ids}
        require(set(selected[table])==ids,"missing relationship fixture")
    categories={r["category_id"] for r in selected["posts"].values()}
    selected["categories"]={r["id"]:r for r in dataset.rows("categories",manifest["post_count"],manifest["seed"]) if r["id"] in categories}
    require(set(selected["categories"])==categories,"missing category fixture")
    evidence.update(kind="LOGICAL_RELATION_TRAVERSAL_DIAGNOSTIC",platform=platform,status="INCOMPLETE",
                    ranked_ready=False,cap_seconds=CAP,contract="three native point GETs; comment -> post -> category",
                    native_join_equivalence="NOT_ESTABLISHED",graphs=0,verified_records=0,verified_links=0,
                    foreign_denied=0,anonymous_denied=0,checks=[])
    start=time.monotonic()
    def get(table,want,token):
        require(time.monotonic()-start<CAP-5,"relationship deadline exceeded")
        path=path_for(platform,table,want["id"],want.keys())
        if direct_rest:
            path=path.removeprefix("/rest/v1")
        auth=dict(headers)
        if token is not None:
            if platform=="appwrite":
                auth["X-Appwrite-JWT"]=token
            else:
                auth["Authorization"]=("" if platform=="ruxbase" else "Bearer ")+token
        return auth_probe.request(origin,"GET",path,auth)
    def positive(table,want,token,tenant,slot):
        receipt={"tenant_slot":tenant,"graph_slot":slot,"table":table,"kind":"positive","status":"FAIL"}
        evidence["checks"].append(receipt)
        status,body,ms=get(table,want,token)
        receipt["http_status"]=status
        require(status==200,"relationship read failed")
        actual=canonical(platform,body,want)
        require(actual["tenant_id"]==dataset.record_id("t",tenant),"relationship tenant mismatch")
        receipt.update(status="PASS",latency_ms=ms)
        evidence["verified_records"]+=1
        return actual
    def denied(table,want,token,tenant,kind):
        receipt={"tenant_slot":tenant,"table":table,"kind":kind,"status":"FAIL"}
        evidence["checks"].append(receipt)
        status,body,_=get(table,want,token)
        receipt["http_status"]=status
        require(status in (401,403,404) or (platform=="supabase" and status==200 and body==[]),
                "related record exposed")
        receipt["status"]="PASS"
        evidence[kind+"_denied"]+=1
    try:
        for tenant,token in enumerate(tokens):
            for slot in (0,1):
                comment=selected["comments"][dataset.record_id("c",tenant+slot*dataset.TENANTS)]
                observed_comment=positive("comments",comment,token,tenant,slot)
                # Follow the returned identifiers only after validating against
                # the canonical expected record, never trust arbitrary paths.
                post=selected["posts"][observed_comment["post_id"]]
                observed_post=positive("posts",post,token,tenant,slot)
                category=selected["categories"][observed_post["category_id"]]
                observed_category=positive("categories",category,token,tenant,slot)
                require(observed_comment["post_id"]==observed_post["id"] and
                        observed_post["category_id"]==observed_category["id"],"relationship link mismatch")
                evidence["verified_links"]+=2
                evidence["graphs"]+=1
                # Independently prove each reachable record is denied to the
                # other tenant and anonymous actor.
                for table,want in (("comments",comment),("posts",post),("categories",category)):
                    denied(table,want,tokens[1-tenant],tenant,"foreign")
                    denied(table,want,None,tenant,"anonymous")
        require((evidence["graphs"],evidence["verified_records"],evidence["verified_links"],
                 evidence["foreign_denied"],evidence["anonymous_denied"])==(4,12,8,12,12),
                "relationship coverage incomplete")
        require(time.monotonic()-start<=CAP,"relationship deadline exceeded")
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        evidence["elapsed_seconds"]=time.monotonic()-start
    return evidence
