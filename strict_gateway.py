"""Ordinary-user authorization probes through the full official Supabase gateway.

Independent database reads are verification only; no administrative mutation or
policy change. Synthetic hosted diagnostic, never competitive evidence.
"""
import os
import time

import auth_probe
import read_bench
import dataset

CAP=90


def require(ok,message):
    if not ok:
        raise ValueError(message)


def run(api,snapshot,owner_row,foreign_row,peer_row,tokens,anon,evidence):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    require(len(tokens)==3 and len(set(tokens+[anon]))==4 and all(auth_probe.valid_token(t) for t in tokens+[anon]),
            "distinct ordinary actors and anon key required")
    a,b,c=owner_row,foreign_row,peer_row
    require((a["id"],b["id"],c["id"])==tuple(dataset.record_id("p",i) for i in (0,1,100))
            and a["tenant_id"]==c["tenant_id"]!=b["tenant_id"]
            and a["author_id"]!=c["author_id"],"unexpected fixture identity")
    owner,peer,foreign=tokens
    baseline=[a,b,c]
    start=time.monotonic()
    evidence.update(kind="STRICT_GATEWAY_ORDINARY_POLICY_DIAGNOSTIC",platform="supabase",
                    topology="official_envoy_gateway",status="INCOMPLETE",ranked_ready=False,
                    cap_seconds=CAP,denied_mutations=0,immutable_denials=0,independent_snapshots=0,
                    restored=False,checks=[])
    def deadline():
        require(time.monotonic()-start<CAP,"gateway policy cap exceeded")
    def verify(expected):
        deadline()
        require(snapshot()==expected,"independent persisted state mismatch")
        evidence["independent_snapshots"]+=1
        deadline()
    def call(method,row,token,body=None):
        deadline()
        result=api(method,read_bench.record_path("supabase",row),anon,token,body,
                   "return=representation" if method=="PATCH" else None)
        deadline()
        return result
    def note(label,status):
        item={"case":label,"http_status":status,"status":"INCOMPLETE"}
        evidence["checks"].append(item)
        return item
    def read(label,row,token,want):
        status,body=call("GET",row,token)
        item=note(label,status)
        require(status==200 and body==want,"gateway read authorization mismatch")
        item["status"]="PASS"
    def deny(label,row,token,body,immutable=False):
        status,got=call("PATCH",row,token,body)
        item=note(label,status)
        # Verify the independently persisted state even if the response
        # unexpectedly claimed success. Never restore a forbidden mutation.
        verify(baseline)
        require((status in (401,403,404) and got is None) or (status==200 and got==[]),
                "gateway mutation denial mismatch")
        # Owner-visible immutable-field updates must be rejected, not hidden
        # by a zero-row response (which could signal a broken owner policy).
        if immutable:
            require(status==403,"immutable field privilege denial required")
            evidence["immutable_denials"]+=1
        evidence["denied_mutations"]+=1
        item["status"]="PASS"
    try:
        verify(baseline)
        read("owner_read",a,owner,[a])
        read("peer_read",a,peer,[a])
        read("foreign_read",b,foreign,[b])
        read("owner_foreign_denied",b,owner,[])
        read("foreign_owner_denied",a,foreign,[])
        read("anonymous_denied",a,None,[])
        for label,row,token in (("peer_update_denied",a,peer),("foreign_update_denied",a,foreign),
                                ("anonymous_update_denied",a,None),("owner_cross_tenant_denied",b,owner)):
            deny(label,row,token,{"title":"Forbidden diagnostic update"})
        for field,value in (("id",dataset.record_id("p",999999)),("tenant_id",b["tenant_id"]),
                            ("author_id",c["author_id"]),("category_id",c["category_id"])):
            require(value!=a[field],"immutable test must change field")
            deny("immutable_"+field,a,owner,{field:value},immutable=True)
        changed=dict(a,title="Strict gateway ordinary update")
        status,body=call("PATCH",a,owner,{"title":changed["title"]})
        item=note("owner_update",status)
        verify([changed,b,c])
        require(status==200 and body==[changed],"owner update mismatch")
        item["status"]="PASS"
        read("peer_updated_read",a,peer,[changed])
        status,body=call("PATCH",a,owner,{"title":a["title"]})
        item=note("owner_restore",status)
        verify(baseline)
        require(status==200 and body==[a],"owner restore mismatch")
        item["status"]="PASS"
        evidence["restored"]=True
        read("owner_restored_read",a,owner,[a])
        read("foreign_final_denied",a,foreign,[])
        read("anonymous_final_denied",a,None,[])
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        evidence["elapsed_seconds"]=time.monotonic()-start
        if evidence["elapsed_seconds"]>CAP:
            evidence["status"]="INCOMPLETE"
    require(evidence["status"]=="DIAGNOSTIC_PASS","gateway policy diagnostic incomplete")
    return evidence
