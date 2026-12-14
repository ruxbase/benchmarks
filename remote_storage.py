"""Ordinary remote file API lifecycle; independent SUT verification remains required."""
import hashlib
import json
import re
import secrets
import time

import dataset
import remote_features as f


def identifier(trial,slot):
    f.need(isinstance(trial,str) and re.fullmatch(r"[a-f0-9]{32}",trial),"unique trial id required")
    return "f"+hashlib.sha256((trial+":"+slot).encode()).hexdigest()[:14]


def run(platform,admission,manifest,actors,evidence):
    f.need(isinstance(admission,f.transport.Admission) and admission.allow_mutations is True,
           "explicit private mutation admission required")
    f.need(platform in ("ruxbase","supabase","appwrite","trailbase"),"unsupported storage platform")
    fid=identifier(admission.trial_id,"owner")
    owner_object_id="x"+fid[1:] if platform=="ruxbase" else fid
    t0,t1=dataset.record_id("t",0),dataset.record_id("t",1)
    u0,u1=dataset.record_id("u",0),dataset.record_id("u",1)
    owner,foreign=actors["owner"],actors["foreign"]
    denied=(400,401,403,404) if platform in ("ruxbase","supabase") else f.DENIED
    evidence.update(status="INCOMPLETE",independent_sut_verification="REQUIRED",
                    fixture_reuse="DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED",
                    trial_object_id=owner_object_id,denied_uploads=0,denied_deletes=0,denied_updates=0,
                    uploaded=0,deleted=0,negative_object_ids=[],scope="ordinary API lifecycle; preprovisioned schema")
    f.actor_checks(platform,admission,manifest,actors)
    def send(method,path,actor,body=None,content_type="application/json"):
        headers=f.headers_for(platform,actors,actor)
        headers["Content-Type"]=content_type
        if platform=="supabase": headers["x-upsert"]="false"
        if platform=="appwrite": headers["Origin"]="http://localhost"
        return f.http_call(admission,method,path,headers,body)
    def json_body(value): return json.dumps(value,separators=(",",":")).encode()
    def expect_denied(reply):
        f.need(reply[0] in denied,"unauthorized operation not denied")
    def negative_upload(slot,actor,build):
        ident=identifier(admission.trial_id,slot)
        evidence["negative_object_ids"].append(ident)
        expect_denied(build(ident,actor))
        evidence["denied_uploads"]+=1
    def expect_bytes(get):
        status,body,_,_=get(owner)
        f.need(status==200 and body==f.DATA,"denied mutation changed bytes")
    evidence["phase"]="negative_upload"
    if platform=="appwrite":
        import appwrite_storage as app
        root=app.PATH+"/files"
        path=root+"/"+fid
        acl=[f'read("user:{u0}")',f'delete("user:{u0}")']
        f.need(send("GET",path,owner)[0]==404,"target object not demonstrably absent")
        def upload(ident,actor):
            boundary=secrets.token_hex(16)
            return send("POST",root,actor,app.multipart(ident,acl,boundary),"multipart/form-data; boundary="+boundary)
        negative_upload("foreign",foreign,upload)
        negative_upload("anonymous",None,upload)
        evidence["phase"]="owner_upload"
        status,raw,_,upload_ms=upload(fid,owner)
        def metadata(body):
            row=json.loads(body)
            f.need(row.get("$id")==fid and row.get("sizeOriginal")==len(f.DATA)
                   and sorted(row.get("$permissions",[]))==sorted(acl),"file identity or ACL mismatch")
        f.need(status==201,"owner upload failed")
        metadata(raw)
        def verify():
            status,raw,_,_=send("GET",path,owner)
            f.need(status==200,"owner metadata missing")
            metadata(raw)
        item={"file_id":fid}
        def delete(actor): return send("DELETE",path,actor)
        def delete_denied(reply): expect_denied(reply)
        def deleted(reply): f.need(reply[0]==204,"owner delete failed")
        def absent(): f.need(send("GET",path,owner)[0]==404,"deleted metadata remains")
    elif platform=="supabase":
        root="/storage/v1/object/bench-protected"
        key=t0+"/"+fid+".bin"
        def upload(ident,actor,tenant=t0):
            return send("POST",root+"/"+tenant+"/"+ident+".bin",actor,f.DATA,"application/octet-stream")
        f.need(send("GET",f.storage_path(platform,{"file_id":fid+".bin"}),owner)[0] in denied,
               "target object already visible")
        negative_upload("wrong_tenant",owner,lambda ident,actor:upload(ident,actor,t1))
        negative_upload("foreign",foreign,upload)
        negative_upload("anonymous",None,upload)
        evidence["phase"]="owner_upload"
        status,_,_,upload_ms=upload(fid,owner)
        f.need(status in (200,201),"owner upload failed")
        item={"file_id":fid+".bin"}
        def verify(): pass  # exact bytes below; independent SQL metadata remains required
        def delete(actor): return send("DELETE",root,actor,json_body({"prefixes":[key]}))
        def delete_denied(reply):
            f.need(reply[0] in denied or (reply[0]==200 and json.loads(reply[1])==[]),"unauthorized delete accepted")
        def deleted(reply):
            f.need(reply[0]==200 and isinstance(json.loads(reply[1]),list) and len(json.loads(reply[1]))==1,
                   "owner delete acknowledgement mismatch")
        def absent(): pass  # protected API check below; no independent absence claim
    elif platform=="trailbase":
        import trailbase_storage as tb
        root=tb.PATH
        user={"id":u0,"tenant_id":t0}
        def upload(ident,actor,who=user):
            return send("POST",root,actor,json_body(tb.payload(who,ident)))
        negative_upload("wrong_tenant",owner,lambda ident,actor:upload(ident,actor,{"id":dataset.record_id("u",2),"tenant_id":t1}))
        negative_upload("wrong_owner",owner,lambda ident,actor:upload(ident,actor,{"id":u1,"tenant_id":t0}))
        negative_upload("foreign",foreign,upload)
        negative_upload("anonymous",None,upload)
        evidence["phase"]="owner_upload"
        status,raw,_,upload_ms=upload(fid,owner)
        f.need(status==200,"owner upload failed")
        ids=json.loads(raw).get("ids")
        f.need(isinstance(ids,list) and len(ids)==1 and isinstance(ids[0],str)
               and re.fullmatch(r"[1-9][0-9]{0,15}",ids[0]),"invalid native record identity")
        path=root+"/"+ids[0]
        evidence["native_record_id"]=ids[0]
        item={"record_id":ids[0]}
        def verify():
            status,raw,_,_=send("GET",path,owner)
            f.need(status==200,"file record missing")
            row=json.loads(raw)
            f.need(row.get("id")==int(ids[0]) and row.get("logical_id")==fid
                   and row.get("tenant_id")==t0 and row.get("author_id")==u0,"file record mismatch")
        def delete(actor): return send("DELETE",path,actor)
        def delete_denied(reply): expect_denied(reply)
        def deleted(reply): f.need(reply[0]==200,"owner delete failed")
        def absent(): f.need(send("GET",path,owner)[0] in denied,"deleted record visible")
    else:
        import live_features as rb
        root=rb.PATH
        ident="x"+fid[1:]
        path=root+"/"+ident
        fields={"id":ident,"tenant_id":t0,"author_id":u0,"title":"Synthetic object"}
        f.need(send("GET",path,owner)[0]==404,"target object not demonstrably absent")
        def upload(logical,actor,tenant=t0):
            boundary=secrets.token_hex(16)
            body=rb.multipart(dict(fields,id=logical,tenant_id=tenant),f.DATA,boundary)
            return send("POST",root,actor,body,"multipart/form-data; boundary="+boundary)
        negative="x"+identifier(admission.trial_id,"wrong_tenant")[1:]
        evidence["negative_object_ids"].append(negative)
        expect_denied(upload(negative,owner,t1))
        evidence["denied_uploads"]+=1
        evidence["phase"]="owner_upload"
        status,raw,_,upload_ms=upload(ident,owner)
        f.need(status==200,"owner upload failed")
        row=json.loads(raw)
        f.need(all(row.get(k)==v for k,v in fields.items()),"file record mismatch")
        filename=row.get("payload")
        f.need(isinstance(filename,str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,255}",filename)
               and filename not in (".",".."),"invalid file name")
        def verify():
            status,raw,_,_=send("GET",path,owner)
            f.need(status==200,"file record missing")
            row=json.loads(raw)
            f.need(all(row.get(k)==v for k,v in fields.items()) and row.get("payload")==filename,"file record mismatch")
        item={"record_id":ident}
        evidence["native_record_id"]=ident
        def delete(actor): return send("DELETE",path,actor)
        def delete_denied(reply): expect_denied(reply)
        def deleted(reply): f.need(reply[0]==204,"owner delete failed")
        def absent(): f.need(send("GET",path,owner)[0]==404,"deleted record visible")
        expect_denied(send("GET",path,foreign))
        evidence["foreign_record_read_denied"]=True
        expect_denied(send("PATCH",path,foreign,json_body({"title":"Forbidden"})))
        evidence["denied_updates"]=1
        verify()
        status,raw,_,update_ms=send("PATCH",path,owner,json_body({"title":"Updated object"}))
        f.need(status==200 and json.loads(raw).get("title")=="Updated object","owner update failed")
        fields["title"]="Updated object"
        verify()
        evidence.update(updated=1,owner_update_ms=update_ms)
    evidence.update(uploaded=1,owner_upload_ms=upload_ms,phase="download_and_isolation")
    verify()
    get=f.storage_download(platform,admission,manifest,actors,item,evidence)
    # The object is confirmed present after every negative create attempt.
    evidence["live_checkpoint_start_unix_ms"]=time.time_ns()//1000000
    for actor in ([actors["peer"],foreign,None] if platform in ("supabase","trailbase") else [foreign,None]):
        delete_denied(delete(actor))
        verify()
        expect_bytes(get)
        evidence["denied_deletes"]+=1
    evidence["live_checkpoint_end_unix_ms"]=time.time_ns()//1000000
    evidence["phase"]="owner_delete"
    reply=delete(owner)
    deleted(reply)
    evidence["owner_delete_ms"]=reply[3]
    absent()
    expect_denied(get(owner))
    f.actor_checks(platform,admission,manifest,actors)
    evidence.update(deleted=1,phase="complete",status="API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED",
                    storage_lifecycle="API_ONLY",scope="ordinary API lifecycle; independent SUT verification required",
                    independent_sut_verification="REQUIRED",
                    cleanup="NOT_ESTABLISHED",negative_upload_persistence="NOT_ESTABLISHED")
