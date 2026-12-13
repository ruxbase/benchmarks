"""Native protected file diagnostic, isolated hosted CI, never ranked."""
import hashlib
import http.client
import json
import os
import re
import secrets
import time

import seed_appwrite as app

BUCKET="bench-protected"
PATH="/v1/storage/buckets/"+BUCKET
DENIED=(401,403,404)
DATA=hashlib.sha256(b"ruxbase-benchmark-storage-v1").digest()*2048


def multipart(file_id,permissions,boundary):
    app.check(bool(re.fullmatch(r"f[0-9a-f]{14}",file_id)),"invalid synthetic file id")
    app.check(bool(re.fullmatch(r"[0-9a-f]{32}",boundary)),"invalid multipart boundary")
    chunks=[]
    for name,value in [("fileId",file_id)]+[("permissions[]",p) for p in permissions]:
        app.check(isinstance(value,str) and not re.search(r"[\r\n]",value),"invalid multipart field")
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="bench.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()+DATA+b"\r\n")
    chunks.append(f'--{boundary}--\r\n'.encode())
    return b"".join(chunks)


def raw(client,method,path,jwt=None,body=None,boundary=None):
    app.check(path.startswith(PATH+"/files"),"invalid storage diagnostic path")
    remaining=client.deadline-time.monotonic()
    app.check(remaining>0,"setup deadline exceeded")
    headers={"X-Appwrite-Project":client.project,"Origin":"http://localhost"}
    if jwt is not None:
        app.check(isinstance(jwt,str) and jwt and len(jwt)<=8192 and not re.search(r"[\r\n]",jwt),"invalid credential")
        headers["X-Appwrite-JWT"]=jwt
    if boundary:
        headers["Content-Type"]="multipart/form-data; boundary="+boundary
    conn=http.client.HTTPConnection("127.0.0.1",client.port,timeout=min(10,remaining))
    begin=time.monotonic()
    try:
        conn.request(method,path,body=body,headers=headers)
        response=conn.getresponse()
        data=response.read(1048577)
        app.check(len(data)<=1048576,"oversized storage reply")
        app.check(time.monotonic()<=client.deadline,"setup deadline exceeded")
        return response.status,data,(time.monotonic()-begin)*1000
    finally:
        conn.close()


def probe(client,key,user,owner,foreign,evidence):
    app.check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
              "storage diagnostic requires fresh hosted CI")
    app.check(client.project=="rbbench-appwrite-ci" and client.port==18080,"isolated official CI project required")
    app.check(owner!=foreign and re.fullmatch(r"u[0-9a-f]{14}",user),"invalid ordinary fixture identity")
    evidence.update(kind="APPWRITE_PROTECTED_FILE_DIAGNOSTIC",status="INCOMPLETE",ranked_ready=False,
                    phase="bucket setup",file_bytes=len(DATA),file_sha256=hashlib.sha256(DATA).hexdigest(),
                    scope="owner-only file ACL; not equivalent tenant-wide file policy",
                    denied_uploads=0,denied_downloads=0,denied_deletes=0,restored=False)
    create_acl=[f'create("user:{user}")']
    file_acl=[f'read("user:{user}")',f'delete("user:{user}")']
    app.check(app.ok(client,"GET","/v1/storage/buckets",(200,),key=key).get("total")==0,"fresh storage required")
    bucket=app.ok(client,"POST","/v1/storage/buckets",(201,),
                  {"bucketId":BUCKET,"name":"Benchmark protected files","permissions":create_acl,
                   "fileSecurity":True,"maximumFileSize":1048576},key=key)
    try:
        app.check(bucket.get("$id")==BUCKET and bucket.get("fileSecurity") is True and
                  bucket.get("$permissions")==create_acl,"bucket ACL mismatch")
        evidence["bucket_settings"]={k:bucket.get(k) for k in ("fileSecurity","maximumFileSize","compression","encryption","antivirus")}
        def upload(fid,token):
            boundary=secrets.token_hex(16)
            return raw(client,"POST",PATH+"/files",token,multipart(fid,file_acl,boundary),boundary)
        evidence["phase"]="negative upload"
        for token in (foreign,None):
            fid="f"+secrets.token_hex(7)
            status,_,_=upload(fid,token)
            app.check(status in DENIED,"unauthorized upload not denied")
            status,_,_=client.request("GET",PATH+"/files/"+fid,key=key)
            app.check(status==404,"denied upload persisted")
            evidence["denied_uploads"]+=1
        fid="f"+secrets.token_hex(7)
        path=PATH+"/files/"+fid
        evidence["phase"]="owner upload"
        status,body,upload_ms=upload(fid,owner)
        app.check(status==201,"owner upload failed")
        def metadata(got):
            app.check(isinstance(got,dict) and got.get("$id")==fid and got.get("sizeOriginal")==len(DATA) and
                      sorted(got.get("$permissions",[]))==sorted(file_acl),"file metadata or ACL mismatch")
        metadata(json.loads(body))
        metadata(app.ok(client,"GET",path,(200,),jwt=owner))
        metadata(app.ok(client,"GET",path,(200,),key=key))
        evidence["uploaded"]=1
        evidence["phase"]="download and isolation"
        status,body,download_ms=raw(client,"GET",path+"/download",owner)
        app.check(status==200 and body==DATA,"protected file bytes mismatch")
        evidence["download_verified"]=True
        for token in (foreign,None):
            status,_,_=raw(client,"GET",path+"/download",token)
            app.check(status in DENIED,"protected file leaked")
            evidence["denied_downloads"]+=1
            status,_,_=raw(client,"DELETE",path,token)
            app.check(status in DENIED,"unauthorized delete not denied")
            evidence["denied_deletes"]+=1
        metadata(app.ok(client,"GET",path,(200,),key=key))
        status,body,_=raw(client,"GET",path+"/download",owner)
        app.check(status==200 and body==DATA,"denied mutation changed bytes")
        evidence["phase"]="owner delete"
        status,_,delete_ms=raw(client,"DELETE",path,owner)
        app.check(status==204,"owner delete failed")
        status,_,_=client.request("GET",path,key=key)
        app.check(status==404,"deleted file metadata remains")
        status,_,_=raw(client,"GET",path+"/download",owner)
        app.check(status in DENIED,"deleted file still accessible")
        app.check(app.ok(client,"GET",PATH+"/files",(200,),key=key).get("total")==0,"unexpected remaining files")
        evidence.update(deleted=1,single_operation_ms={"upload":upload_ms,"download":download_ms,"delete":delete_ms})
    finally:
        status,_,_=client.request("DELETE",PATH,key=key)
        app.check(status==204,"diagnostic bucket cleanup failed")
        status,_,_=client.request("GET",PATH,key=key)
        app.check(status==404,"diagnostic bucket remains")
        evidence["restored"]=True
    evidence.update(status="DIAGNOSTIC_PASS",phase="complete")
