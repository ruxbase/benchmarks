"""Evidence-only owner update contract on synthetic isolated Appwrite CI data.

This table is deliberately NOT part of the canonical benchmark. Never grants
write permissions to the benchmark tables and never enables timed writes.
"""
import os

import dataset
import seed_appwrite as app

TABLE="bench_write_contract"
DENIED=(401,403,404)
REJECTED=(400,401,403,404,409,422)


def classify(status,before,after,proposed):
    if status==200 and after==proposed and before!=proposed:
        return "MUTABLE"
    if status in REJECTED and after==before:
        return "REJECTED_UNCHANGED"
    raise ValueError("unreconciled write contract outcome")


def probe(client,key,manifest,users,owner,peer,foreign):
    app.check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
              "write contract requires fresh hosted CI")
    app.check(client.project=="rbbench-appwrite-ci" and client.port==18080,"isolated official CI project required")
    path=app.DB+"/tables/"+TABLE
    spec=app.table_spec("posts",manifest)
    spec.update(tableId=TABLE,name=TABLE)
    result=app.ok(client,"POST",app.DB+"/tables",(201,202),spec,key=key)
    app.check(result.get("$id")==TABLE and result.get("rowSecurity") is True and result.get("$permissions")==[],
              "isolated table ACL mismatch")
    for col in spec["columns"]:
        app.wait_available(client,path+"/columns/"+col["key"],key)
    row=next(dataset.rows("posts",manifest["post_count"],manifest["seed"]))
    data={k:v for k,v in row.items() if k!="id"}
    acl=[f'read("user:{users[0]["id"]}")',f'read("user:{users[1]["id"]}")',
         f'update("user:{users[0]["id"]}")']
    row_path=path+"/rows/"+row["id"]
    app.ok(client,"POST",path+"/rows",(201,),{"rowId":row["id"],"data":data,"permissions":acl},key=key)

    def snapshot():
        got=app.ok(client,"GET",row_path,(200,),key=key)
        app.check(got.get("$id")==row["id"],"isolated row identity mismatch")
        perms=got.get("$permissions")
        app.check(isinstance(perms,list) and all(isinstance(x,str) for x in perms),"invalid row ACL")
        return {"data":{k:got[k] for k in data},"permissions":sorted(perms)}

    baseline={"data":data,"permissions":sorted(acl)}
    app.check(snapshot()==baseline,"isolated row baseline mismatch")

    def restore():
        if snapshot()!=baseline:
            app.ok(client,"PATCH",row_path,(200,),{"data":data,"permissions":acl},key=key)
        app.check(snapshot()==baseline,"isolated row restoration failed")

    result={"kind":"APPWRITE_OWNER_CONTRACT_DIAGNOSTIC","ranked_ready":False,
            "scope":"synthetic isolated table only","native_mixed_enabled":False,
            "denials":0,"owner_content_update":False,"probes":{}}
    try:
        app.check(app.match(app.ok(client,"GET",row_path,(200,),jwt=peer),row),"peer positive read failed")
        for actor in (peer,foreign,None):
            status,_,_=client.request("PATCH",row_path,{"data":{"title":"Denied diagnostic"}},jwt=actor)
            app.check(status in DENIED and snapshot()==baseline,"nonowner mutation denial failed")
            result["denials"]+=1
        status,_,_=client.request("GET",row_path,jwt=foreign)
        app.check(status in DENIED,"foreign read not denied")
        status,_,_=client.request("GET",row_path)
        app.check(status in DENIED,"anonymous read not denied")
        content=dict(data,title="Synthetic owner update")
        app.ok(client,"PATCH",row_path,(200,),{"data":{"title":content["title"]}},jwt=owner)
        app.check(snapshot()=={"data":content,"permissions":sorted(acl)},"owner content update did not persist")
        app.ok(client,"PATCH",row_path,(200,),{"data":{"title":data["title"]}},jwt=owner)
        app.check(snapshot()==baseline,"owner content restoration failed")
        result["owner_content_update"]=True

        category=next(r["id"] for r in dataset.rows("categories",manifest["post_count"],manifest["seed"])
                      if r["tenant_id"]==row["tenant_id"] and r["id"]!=row["category_id"])
        proposals=[
            ("tenant_reference",{"data":{"tenant_id":users[2]["tenant_id"]}}),
            ("author_reference",{"data":{"author_id":users[1]["id"]}}),
            ("category_reference",{"data":{"category_id":category}}),
            # Test removal of a synthetic peer's permission, not public sharing.
            ("row_acl",{"permissions":[acl[0],acl[2]]}),
        ]
        for name,payload in proposals:
            proposed={"data":dict(data,**payload.get("data",{})),
                      "permissions":sorted(payload.get("permissions",acl))}
            try:
                status,_,_=client.request("PATCH",row_path,payload,jwt=owner)
                observed=snapshot()
                result["probes"][name]={"http_status":status,"outcome":classify(status,baseline,observed,proposed)}
            finally:
                restore()
        result["disposition"]="NOT_EQUIVALENT" if any(p["outcome"]=="MUTABLE" for p in result["probes"].values()) else "PROBES_DENIED_REVIEW_REQUIRED"
        app.check(len(result["probes"])==4,"missing contract evidence")
    finally:
        restore()
    result["restored"]=True
    # Ensure the actual benchmark table still has its original read-only ACL.
    canonical=app.ok(client,"GET",app.table_path("posts")+"/rows/"+row["id"],(200,),key=key)
    app.check(app.match(canonical,row) and sorted(canonical.get("$permissions",[]))==sorted(acl[:2]),
              "canonical benchmark row changed")
    result["canonical_read_only_verified"]=True
    result["status"]="DIAGNOSTIC_PASS"
    return result
