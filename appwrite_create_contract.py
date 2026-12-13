"""Evidence-only Appwrite ordinary create/read/delete contract.

Table-level peer read is deliberately a single synthetic tenant ACL, not a
general tenant predicate. No canonical table writes or ranked enablement.
"""
import os
import secrets
import time
import seed_appwrite as app

TABLE="bench_create_contract"
DENIED=(400,401,403,404,409,422)
CAP=60


def classify(status,observed,want,acl):
    if status in DENIED and observed is None:
        return "REJECTED_ABSENT"
    if status==201 and app.match(observed,want) and sorted(observed.get("$permissions",[]))==sorted(acl):
        return "ACCEPTED_PERSISTED"
    raise ValueError("unreconciled create contract outcome")


def probe(client,key,users,owner,peer,foreign,evidence):
    app.check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
              "fresh hosted CI required")
    app.check(client.project=="rbbench-appwrite-ci" and client.port==18080 and len({owner,peer,foreign,key})==4,
              "isolated official CI project required")
    u,p,f=users[:3]
    app.check(u["tenant_id"]==p["tenant_id"]!=f["tenant_id"],"wrong actor fixture")
    table=app.DB+"/tables/"+TABLE
    rows=table+"/rows"
    acl=[f'read("user:{u["id"]}")',f'delete("user:{u["id"]}")']
    table_acl=[f'create("user:{u["id"]}")',f'read("user:{p["id"]}")']
    spec={"tableId":TABLE,"name":TABLE,"permissions":table_acl,"rowSecurity":True,"enabled":True,
          "columns":[{"key":k,"type":"varchar","size":size,"required":True}
                     for k,size in (("tenant_id",15),("author_id",15),("title",128),("body",512))]}
    evidence.update(kind="APPWRITE_CREATE_DELETE_CONTRACT_DIAGNOSTIC",status="INCOMPLETE",ranked_ready=False,
                    scope="single synthetic tenant table ACL; owner row read/delete; no canonical write grant",
                    native_crud_enabled=False,disposition="UNRESOLVED",probes={},cleanup="NOT_VERIFIED")
    result=app.ok(client,"POST",app.DB+"/tables",(201,202),spec,key=key)
    app.check(result.get("$id")==TABLE and result.get("rowSecurity") is True and
              sorted(result.get("$permissions",[]))==sorted(table_acl),"table ACL mismatch")
    for col in spec["columns"]:
        app.wait_available(client,table+"/columns/"+col["key"],key)
    start=time.monotonic()
    def check_time():
        app.check(time.monotonic()-start<CAP-10,"create contract deadline exceeded")
    def want(tenant,author):
        return {"id":"x"+secrets.token_hex(7),"tenant_id":tenant,"author_id":author,
                "title":"Benchmark CRUD record","body":"synthetic lifecycle payload"}
    def snapshot(row):
        status,got,_=client.request("GET",rows+"/"+row["id"],key=key)
        if status==404:
            return None
        app.check(status==200 and isinstance(got,dict),"independent row lookup failed")
        return got
    def create(row,token):
        check_time()
        return client.request("POST",rows,{"rowId":row["id"],"data":{k:v for k,v in row.items() if k!="id"},
                                            "permissions":acl},jwt=token)
    def delete(row,token):
        check_time()
        return client.request("DELETE",rows+"/"+row["id"],jwt=token)
    def empty():
        return app.ok(client,"GET",rows,(200,),key=key).get("total")==0
    app.check(empty(),"fresh isolated table required")
    pending=[]
    def track(row):
        pending.append(row)
        return row
    def remove(row):
        if snapshot(row) is not None:
            status,_,_=delete(row,owner)
            app.check(status==204 and snapshot(row) is None,"owner cleanup failed")
    try:
        row=track(want(u["tenant_id"],u["id"]))
        status,body,_=create(row,owner)
        app.check(status==201 and app.match(body,row) and classify(status,snapshot(row),row,acl)=="ACCEPTED_PERSISTED",
                  "owner create mismatch")
        evidence["created"]=1
        for token in (owner,peer):
            status,body,_=client.request("GET",rows+"/"+row["id"],jwt=token)
            app.check(status==200 and app.match(body,row),"authorized read mismatch")
        evidence["authorized_reads"]=2
        for token in (foreign,None):
            status,_,_=client.request("GET",rows+"/"+row["id"],jwt=token)
            app.check(status in DENIED,"forbidden read accepted")
        evidence["read_denied"]=2
        for token in (peer,foreign,None):
            status,_,_=delete(row,token)
            app.check(status in DENIED and classify(201,snapshot(row),row,acl)=="ACCEPTED_PERSISTED",
                      "forbidden deletion changed row")
        evidence["delete_denied"]=3
        remove(row)
        evidence["deleted"]=1
        for name,token,bad in (
            ("foreign_actor",foreign,want(u["tenant_id"],u["id"])),
            ("anonymous_actor",None,want(u["tenant_id"],u["id"])),
            ("spoof_tenant",owner,want(f["tenant_id"],f["id"])),
            ("spoof_author",owner,want(u["tenant_id"],p["id"]))):
            track(bad)
            status,_,_=create(bad,token)
            outcome=classify(status,snapshot(bad),bad,acl)
            evidence["probes"][name]={"http_status":status,"outcome":outcome}
            if name in ("foreign_actor","anonymous_actor"):
                app.check(outcome=="REJECTED_ABSENT","unauthorized actor created row")
            remove(bad)
            app.check(empty(),"isolated table not empty after probe")
        app.check(len(evidence["probes"])==4 and time.monotonic()-start<=CAP,"incomplete create contract")
        evidence["disposition"]="NOT_EQUIVALENT" if any(x["outcome"]=="ACCEPTED_PERSISTED" for x in evidence["probes"].values()) else "PROBES_DENIED_REVIEW_REQUIRED"
    finally:
        # Never use a privileged write to make a failed ordinary contract pass.
        try:
            for row in pending:
                remove(row)
            evidence["cleanup"]="PASS" if empty() else "FAIL"
        finally:
            evidence["elapsed_seconds"]=time.monotonic()-start
    app.check(evidence["cleanup"]=="PASS","isolated CRUD cleanup incomplete")
    evidence["status"]="DIAGNOSTIC_PASS"
    return evidence
