"""Native Supabase private storage diagnostic, fresh hosted CI only."""
import hashlib
import http.client
import json
import os
import re
import secrets
import time
import uuid

PORT=18500
BUCKET="bench-protected"
DATA=hashlib.sha256(b"ruxbase-benchmark-storage-v1").digest()*2048
# Storage can conceal RLS-denied objects using not-found/400 responses.
DENIED=(400,401,403,404)
TENANT="(select tenant_id from public.bench_users where auth_id=(select auth.uid()))"
PREDICATE=f"bucket_id = '{BUCKET}' AND split_part(name,'/',1) = {TENANT}"
OWNER=f"{PREDICATE} AND owner_id = (select auth.uid())::text"
POLICIES=f"""
BEGIN;
CREATE POLICY bench_storage_read ON storage.objects FOR SELECT TO authenticated USING ({PREDICATE});
CREATE POLICY bench_storage_insert ON storage.objects FOR INSERT TO authenticated WITH CHECK ({OWNER});
CREATE POLICY bench_storage_delete ON storage.objects FOR DELETE TO authenticated USING ({OWNER});
COMMIT;
"""
DROP_POLICIES="""
BEGIN;
DROP POLICY bench_storage_read ON storage.objects;
DROP POLICY bench_storage_insert ON storage.objects;
DROP POLICY bench_storage_delete ON storage.objects;
COMMIT;
"""


def check(ok,reason):
    if not ok:
        raise ValueError(reason)


def _request(method,path,token,body=None,content_type="application/json",*,gateway=False,apikey=None):
    check(path.startswith(("/bucket","/object/")) and not path.startswith("//"),"invalid storage path")
    check(isinstance(token,str) and token and len(token)<=8192 and not re.search(r"[\r\n]",token),"invalid token")
    if gateway:
        check(isinstance(apikey,str) and 0<len(apikey)<=8192 and not re.search(r"[\r\n]",apikey),"invalid API key")
    headers={"Authorization":"Bearer "+token,"Content-Type":content_type,"x-upsert":"false"}
    if gateway:
        headers["apikey"]=apikey
    conn=http.client.HTTPConnection("127.0.0.1",18080 if gateway else PORT,timeout=5)
    start=time.monotonic()
    try:
        conn.request(method,("/storage/v1"+path) if gateway else path,body=body,headers=headers)
        r=conn.getresponse()
        data=r.read(1048577)
        check(len(data)<=1048576,"oversized storage reply")
        return r.status,data,(time.monotonic()-start)*1000
    finally:
        conn.close()


def request(method,path,token,body=None,content_type="application/json"):
    return _request(method,path,token,body,content_type)


def gateway_request(service,anon,method,path,token,body=None,content_type="application/json"):
    check(service!=anon and isinstance(service,str) and isinstance(anon,str),"invalid credential classes")
    return _request(method,path,token,body,content_type,gateway=True,apikey=service if token==service else anon)


def object_name(tenant):
    check(bool(re.fullmatch(r"t[0-9a-f]{14}",tenant)),"invalid synthetic tenant")
    return tenant+"/f"+secrets.token_hex(7)+".bin"


def probe(service,anon,owner,peer,foreign,owner_id,tenant,other,sql,evidence,*,gateway=False):
    check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
          "fresh hosted CI required")
    check(str(uuid.UUID(owner_id))==owner_id and tenant!=other and len({anon,owner,peer,foreign,service})==5,"invalid fixture identity")
    check(type(gateway) is bool,"invalid gateway selection")
    send=(lambda *args:gateway_request(service,anon,*args)) if gateway else request
    name=object_name(tenant)
    foreign_name=object_name(other)
    anon_name=object_name(tenant)
    base="/object/"+BUCKET
    evidence.update(kind="SUPABASE_PROTECTED_FILE_DIAGNOSTIC",status="INCOMPLETE",ranked_ready=False,
                    topology="official_envoy_gateway" if gateway else "direct_backend",
                    phase="setup",file_bytes=len(DATA),file_sha256=hashlib.sha256(DATA).hexdigest(),
                    scope="tenant read; owner insert/delete",denied_uploads=0,denied_downloads=0,denied_deletes=0)
    def count():
        return int(sql("SELECT count(*) FROM storage.objects WHERE bucket_id='"+BUCKET+"';").strip())
    def upload(key,token):
        return send("POST",base+"/"+key,token,DATA,"application/octet-stream")
    def download(key,token):
        return send("GET","/object/authenticated/"+BUCKET+"/"+key,token)
    def delete(key,token):
        return send("DELETE",base,token,json.dumps({"prefixes":[key]}).encode())
    def verify_metadata():
        actual=sql("SELECT json_build_object('name',name,'owner_id',owner_id,'size',metadata->>'size') FROM storage.objects WHERE bucket_id='"+BUCKET+"';").strip()
        check(json.loads(actual)=={"name":name,"owner_id":owner_id,"size":str(len(DATA))},"object metadata mismatch")
    check(sql("SELECT count(*) FROM storage.buckets;").strip()=="0","fresh storage required")
    check(sql("SELECT relrowsecurity FROM pg_class WHERE oid='storage.objects'::regclass;").strip()=="t","storage RLS required")
    sql(POLICIES)
    bucket_created=False
    try:
        status,_,_=send("POST","/bucket",service,json.dumps({"id":BUCKET,"name":BUCKET,"public":False,"file_size_limit":1048576}).encode())
        check(status in (200,201),"bucket setup failed")
        bucket_created=True
        check(sql("SELECT public FROM storage.buckets WHERE id='"+BUCKET+"';").strip()=="f","private bucket required")
        evidence["phase"]="negative upload"
        for key,token in ((foreign_name,owner),(name,foreign),(anon_name,anon)):
            status,_,_=upload(key,token)
            check(status in DENIED and count()==0,"unauthorized upload persisted or accepted")
            evidence["denied_uploads"]+=1
        evidence["phase"]="owner upload"
        status,_,upload_ms=upload(name,owner)
        check(status in (200,201),"owner upload failed")
        verify_metadata()
        evidence["uploaded"]=1
        evidence["phase"]="download and isolation"
        status,data,download_ms=download(name,owner)
        check(status==200 and data==DATA,"owner download mismatch")
        status,data,_=download(name,peer)
        check(status==200 and data==DATA,"tenant peer download mismatch")
        evidence["download_verified"]=True
        evidence["peer_download_verified"]=True
        for token in (foreign,anon):
            status,_,_=download(name,token)
            check(status in DENIED,"protected file leaked")
            evidence["denied_downloads"]+=1
        for token in (peer,foreign,anon):
            status,body,_=delete(name,token)
            # Native delete can return an empty successful list when RLS filters rows.
            check(status in DENIED or (status==200 and json.loads(body)==[]),"unauthorized delete accepted")
            verify_metadata()
            status,data,_=download(name,owner)
            check(status==200 and data==DATA,"denied delete changed bytes")
            evidence["denied_deletes"]+=1
        evidence["phase"]="owner delete"
        status,body,delete_ms=delete(name,owner)
        check(status==200 and isinstance(json.loads(body),list) and len(json.loads(body))==1 and count()==0,"owner delete failed")
        status,_,_=download(name,owner)
        check(status in DENIED,"deleted object remains accessible")
        evidence.update(deleted=1,single_operation_ms={"upload":upload_ms,"download":download_ms,"delete":delete_ms})
    finally:
        if bucket_created:
            # Independent cleanup through native Storage API only, never SQL object deletion.
            for key in (name,foreign_name,anon_name):
                if count():
                    delete(key,service)
            check(count()==0,"storage cleanup incomplete")
            status,_,_=send("DELETE","/bucket/"+BUCKET,service)
            check(status in (200,204),"bucket cleanup failed")
            check(sql("SELECT count(*) FROM storage.buckets;").strip()=="0","bucket remains")
        sql(DROP_POLICIES)
        evidence["cleanup"]="PASS"
    evidence.update(status="DIAGNOSTIC_PASS",phase="complete")
