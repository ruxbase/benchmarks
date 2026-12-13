"""Native TrailBase single-file Record API, disposable local depot only."""
import base64
import hashlib
import http.client
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid

PATH="/api/records/v1/bench_files"
DATA=hashlib.sha256(b"ruxbase-benchmark-storage-v1").digest()*2048
DENIED=(401,403,404)
SCHEMA="""CREATE TABLE bench_files (
 id INTEGER PRIMARY KEY,
 logical_id TEXT NOT NULL UNIQUE,
 tenant_id TEXT NOT NULL REFERENCES bench_tenants(logical_id),
 author_id TEXT NOT NULL,
 payload TEXT NOT NULL CHECK(jsonschema('std.FileUpload', payload)),
 FOREIGN KEY(tenant_id,author_id) REFERENCES bench_users(tenant_id,logical_id)
) STRICT;
"""
READ="_ROW_.tenant_id = (SELECT tenant_id FROM bench_users WHERE auth_id = _USER_.id)"
OWNER=READ+" AND _ROW_.author_id = (SELECT logical_id FROM bench_users WHERE auth_id = _USER_.id)"
CREATE="_REQ_.tenant_id = (SELECT tenant_id FROM bench_users WHERE auth_id = _USER_.id) AND _REQ_.author_id = (SELECT logical_id FROM bench_users WHERE auth_id = _USER_.id)"


def check(ok,reason):
    if not ok:
        raise ValueError(reason)


def config_entry():
    return ('{ name: "bench_files" table_name: "bench_files" acl_authenticated: [CREATE, READ, DELETE]'
            +' create_access_rule: '+json.dumps(CREATE)+' read_access_rule: '+json.dumps(READ)
            +' delete_access_rule: '+json.dumps(OWNER)+' }')


def payload(user,ident):
    check(bool(re.fullmatch(r"f[0-9a-f]{14}",ident)),"invalid file identifier")
    check(bool(re.fullmatch(r"t[0-9a-f]{14}",user["tenant_id"])) and
          bool(re.fullmatch(r"u[0-9a-f]{14}",user["id"])),"invalid user fixture")
    return {"logical_id":ident,"tenant_id":user["tenant_id"],"author_id":user["id"],
            "payload":{"filename":"bench.bin","content_type":"application/octet-stream",
                       "data":base64.urlsafe_b64encode(DATA).decode("ascii")}}


def request(port,method,path,token=None,body=None):
    check(port==18400 and (path==PATH or path.startswith(PATH+"/")),"invalid diagnostic target")
    headers={"Content-Type":"application/json"}
    if token:
        check(isinstance(token,str) and len(token)<=8192 and not re.search(r"[\r\n]",token),"invalid token")
        headers["Authorization"]="Bearer "+token
    raw=json.dumps(body,separators=(",",":")).encode() if body is not None else None
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
    begin=time.monotonic()
    try:
        conn.request(method,path,body=raw,headers=headers)
        response=conn.getresponse()
        data=response.read(1048577)
        check(len(data)<=1048576,"oversized file response")
        return response.status,data,(time.monotonic()-begin)*1000
    finally:
        conn.close()


def probe(port,depot,user,peer,other,owner,peer_token,foreign,evidence):
    check(user["tenant_id"]==peer["tenant_id"]!=other["tenant_id"] and len({owner,peer_token,foreign})==3,
          "invalid file actors")
    depot=Path(depot).resolve(strict=True)
    dbpath=depot/"data/main.db"
    uploads=depot/"uploads"
    check(dbpath.is_file() and uploads.is_dir() and not uploads.is_symlink(),"fresh depot required")
    evidence.update(kind="TRAILBASE_PROTECTED_FILE_DIAGNOSTIC",status="INCOMPLETE",ranked_ready=False,
                    phase="setup",file_bytes=len(DATA),file_sha256=hashlib.sha256(DATA).hexdigest(),
                    upload_encoding="json_base64",scope="tenant read; owner create/delete",
                    denied_uploads=0,denied_downloads=0,denied_deletes=0)
    def rows():
        with sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
            return db.execute("SELECT id,logical_id,tenant_id,author_id,payload FROM bench_files").fetchall()
    def empty():
        return not rows() and not list(uploads.iterdir())
    check(empty(),"fresh file fixture required")
    ident="f"+secrets.token_hex(7)
    want=payload(user,ident)
    path=None
    try:
        evidence["phase"]="negative upload"
        for actor,data in ((owner,payload(other,"f"+secrets.token_hex(7))),
                           (owner,payload(peer,"f"+secrets.token_hex(7))),
                           (foreign,want),(None,want)):
            status,_,_=request(port,"POST",PATH,actor,data)
            check(status in DENIED and not rows(),"unauthorized create accepted")
            evidence["denied_uploads"]+=1
        evidence["phase"]="owner upload"
        status,body,upload_ms=request(port,"POST",PATH,owner,want)
        check(status==200,"owner upload failed")
        ids=json.loads(body).get("ids")
        check(isinstance(ids,list) and len(ids)==1 and isinstance(ids[0],str) and
              bool(re.fullmatch(r"[1-9][0-9]{0,15}",ids[0])),"invalid created record id")
        native_id=int(ids[0])
        path=PATH+"/"+ids[0]
        file_path=path+"/file/payload"
        def verify():
            current=rows()
            check(len(current)==1 and current[0][:4]==(native_id,ident,user["tenant_id"],user["id"]),
                  "file row identity mismatch")
            metadata=json.loads(current[0][4])
            oid=uuid.UUID(metadata["id"])
            check(oid.version==4 and metadata["original_filename"]=="bench.bin","file metadata mismatch")
            physical=uploads/str(oid)
            check(physical.is_file() and not physical.is_symlink() and physical.read_bytes()==DATA and
                  list(uploads.iterdir())==[physical],"physical file mismatch")
        verify()
        evidence["uploaded"]=1
        evidence["phase"]="download and isolation"
        for actor in (owner,peer_token):
            status,body,ms=request(port,"GET",file_path,actor)
            check(status==200 and body==DATA,"authorized download mismatch")
            if actor==owner:
                download_ms=ms
                evidence["download_verified"]=True
            else:
                evidence["peer_download_verified"]=True
        for actor in (foreign,None):
            status,_,_=request(port,"GET",file_path,actor)
            check(status in DENIED,"protected file leaked")
            evidence["denied_downloads"]+=1
        for actor in (peer_token,foreign,None):
            status,_,_=request(port,"DELETE",path,actor)
            check(status in DENIED,"unauthorized delete accepted")
            verify()
            evidence["denied_deletes"]+=1
        evidence["phase"]="owner delete"
        status,_,delete_ms=request(port,"DELETE",path,owner)
        check(status==200 and not rows(),"owner delete failed")
        status,_,_=request(port,"GET",file_path,owner)
        check(status in DENIED,"deleted file accessible")
        evidence.update(deleted=1,single_operation_ms={"upload":upload_ms,"download":download_ms,"delete":delete_ms})
        path=None
    finally:
        if path is not None and rows():
            request(port,"DELETE",path,owner)
        # Native removal is asynchronous; bounded polling, never manually unlink.
        end=time.monotonic()+5
        while not empty() and time.monotonic()<end:
            time.sleep(0.05)
        check(empty(),"native file cleanup incomplete")
        evidence["cleanup"]="PASS"
    evidence.update(status="DIAGNOSTIC_PASS",phase="complete")
