"""Bounded ordinary-user create/read/delete contract in an isolated table.

Canonical post update is tested separately. No production tables, no privileged
mutation during the measured operations, no Appwrite equivalence claim.
"""
import json
import os
import secrets
import time
from urllib.parse import urlencode

import auth_probe
import dataset
import read_bench

TABLE="bench_crud"
FIELDS=("id","tenant_id","author_id","title","body")
CAP=60
SUPPORTED=("ruxbase","supabase","trailbase")
DENIED=(400,401,403,404)
TENANT="(select tenant_id from public.bench_users where auth_id=(select auth.uid()))"
USER="(select id from public.bench_users where auth_id=(select auth.uid()))"
PG_SCHEMA=f"""
BEGIN;
CREATE TABLE public.bench_crud (
 id text PRIMARY KEY, tenant_id text NOT NULL REFERENCES public.bench_tenants(id),
 author_id text NOT NULL, title text NOT NULL, body text NOT NULL,
 FOREIGN KEY(tenant_id,author_id) REFERENCES public.bench_users(tenant_id,id)
);
ALTER TABLE public.bench_crud ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bench_crud FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON public.bench_crud TO authenticated;
CREATE POLICY bench_crud_read ON public.bench_crud FOR SELECT TO authenticated USING (tenant_id={TENANT});
CREATE POLICY bench_crud_create ON public.bench_crud FOR INSERT TO authenticated WITH CHECK (tenant_id={TENANT} AND author_id={USER});
CREATE POLICY bench_crud_delete ON public.bench_crud FOR DELETE TO authenticated USING (tenant_id={TENANT} AND author_id={USER});
NOTIFY pgrst, 'reload schema';
COMMIT;
"""
SQLITE_SCHEMA="""
CREATE TABLE bench_crud (
 id INTEGER PRIMARY KEY, logical_id TEXT NOT NULL UNIQUE,
 tenant_id TEXT NOT NULL REFERENCES bench_tenants(logical_id),
 author_id TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 FOREIGN KEY(tenant_id,author_id) REFERENCES bench_users(tenant_id,logical_id)
) STRICT;
"""


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def trailbase_config():
    from trailbase_storage import READ,OWNER,CREATE
    return ('{ name: "bench_crud" table_name: "bench_crud" acl_authenticated: [CREATE, READ, DELETE]'
            +' create_access_rule: '+json.dumps(CREATE)+' read_access_rule: '+json.dumps(READ)
            +' delete_access_rule: '+json.dumps(OWNER)+' }')


def ruxbase_schema(tenant_collection,user_collection):
    import seed_ruxbase as seed
    return {"name":TABLE,"type":"base","fields":[seed.relation("tenant_id",tenant_collection),
            seed.relation("author_id",user_collection),seed.field("title",required=True),seed.field("body",required=True)],
            "listRule":seed.READ_RULE,"viewRule":seed.READ_RULE,
            "createRule":'@request.auth.id != "" && @request.body.tenant_id = @request.auth.tenant_id && @request.body.author_id = @request.auth.id',
            "deleteRule":seed.READ_RULE+' && author_id = @request.auth.id',"updateRule":None}


def base_path(platform,*,gateway=False):
    require(not gateway or platform=="supabase","gateway requires Supabase")
    return {"ruxbase":"/api/collections/bench_crud/records",
            "supabase":"/rest/v1/bench_crud" if gateway else "/bench_crud",
            "trailbase":"/api/records/v1/bench_crud"}[platform]


def canonical(platform,row):
    require(isinstance(row,dict),"invalid CRUD row")
    result={k:row.get(k) for k in FIELDS}
    if platform=="trailbase":
        require(type(row.get("id")) is int and row["id"]>0,"invalid native record id")
        result["id"]=row.get("logical_id")
    require(all(type(v) is str for v in result.values()),"invalid CRUD field types")
    return result


def run(platform,origin,tokens,scan,evidence,*,anon_key=None,deadline=None,gateway=False):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    require(platform in SUPPORTED and len(tokens)==3 and len(set(tokens))==3 and
            all(auth_probe.valid_token(x) for x in tokens),"three ordinary actor tokens required")
    read_bench.target_origin(origin)
    owner,peer,foreign=tokens
    base=base_path(platform,gateway=gateway)
    headers={"Content-Type":"application/json","Accept":"application/json"}
    if platform=="supabase":
        require(auth_probe.valid_token(anon_key) and anon_key not in tokens,"anonymous key required")
        headers.update(apikey=anon_key,Authorization="Bearer "+anon_key,Prefer="return=representation")
    start=time.monotonic()
    limit=min(start+CAP,deadline) if deadline is not None else start+CAP
    evidence.update(kind="ORDINARY_CREATE_READ_DELETE_DIAGNOSTIC",platform=platform,status="INCOMPLETE",
                    ranked_ready=False,scope="isolated bench_crud; tenant read, owner create/delete; no update grant",
                    topology="official_envoy_gateway" if gateway else ("direct_rest" if platform=="supabase" else "native_api"),
                    cap_seconds=CAP,created=0,read_verified=0,deleted=0,create_denied=0,read_denied=0,
                    delete_denied=0,checks=[],cleanup="NOT_VERIFIED")
    def call(method,path,token,body=None):
        require(time.monotonic()<limit-5,"CRUD deadline exceeded")
        auth=dict(headers)
        if token:
            auth["Authorization"]=("" if platform=="ruxbase" else "Bearer ")+token
        if platform=="trailbase" and method=="DELETE":
            return auth_probe.request(origin,method,path,auth,body,raw_success=True)
        return auth_probe.request(origin,method,path,auth,body)
    def record_path(want,native):
        if platform=="supabase":
            return base+"?"+urlencode({"id":"eq."+want["id"],"select":",".join(FIELDS)})
        return base+"/"+str(native if platform=="trailbase" else want["id"])
    def item(tenant,author):
        return {"id":"x"+secrets.token_hex(7),"tenant_id":dataset.record_id("t",tenant),
                "author_id":dataset.record_id("u",author),"title":"Benchmark CRUD record","body":"synthetic lifecycle payload"}
    def wire(want):
        body=dict(want)
        if platform=="trailbase":
            body["logical_id"]=body.pop("id")
        return body
    def verify(want):
        rows=scan()
        require(isinstance(rows,list) and len(rows)==1 and canonical(platform,rows[0])==want,
                "independent persisted record mismatch")
        return rows[0]["id"]
    def read_match(body,want,native):
        if platform=="supabase":
            require(isinstance(body,list) and len(body)==1,"invalid read envelope")
            body=body[0]
        require(canonical(platform,body)==want and body["id"]==native,"record read mismatch")
    def hidden(status,body):
        return status in DENIED or (platform=="supabase" and status==200 and body==[])
    def note(kind,status):
        entry={"kind":kind,"http_status":status,"status":"FAIL"}
        evidence["checks"].append(entry)
        return entry
    require(scan()==[],"fresh isolated CRUD table required")
    want=item(0,0)
    evidence["synthetic_record_id"]=want["id"]
    path=None
    try:
        for token,bad in ((owner,item(1,2)),(owner,item(0,1)),(foreign,item(0,0)),(None,item(0,0))):
            status,body,_=call("POST",base,token,wire(bad))
            check=note("forbidden_create",status)
            require(status in DENIED and scan()==[],"forbidden creation accepted or persisted")
            check["status"]="PASS"
            evidence["create_denied"]+=1
        status,body,ms=call("POST",base,owner,wire(want))
        check=note("owner_create",status)
        require(status==(201 if platform=="supabase" else 200),"owner create failed")
        native=verify(want)
        path=record_path(want,native)
        if platform=="trailbase":
            require(isinstance(body,dict) and body.get("ids")==[str(native)],"native create identity mismatch")
        else:
            read_match(body,want,native)
        check.update(status="PASS",latency_ms=ms)
        evidence["created"]=1
        for token in (owner,peer):
            status,body,ms=call("GET",path,token)
            check=note("authorized_read",status)
            require(status==200,"authorized read failed")
            read_match(body,want,native)
            check.update(status="PASS",latency_ms=ms)
            evidence["read_verified"]+=1
        for token in (foreign,None):
            status,body,_=call("GET",path,token)
            check=note("forbidden_read",status)
            require(hidden(status,body),"foreign or anonymous record exposed")
            check["status"]="PASS"
            evidence["read_denied"]+=1
        for token in (peer,foreign,None):
            status,body,_=call("DELETE",path,token)
            check=note("forbidden_delete",status)
            require(hidden(status,body) and verify(want)==native,"forbidden deletion accepted or changed state")
            check["status"]="PASS"
            evidence["delete_denied"]+=1
        status,body,ms=call("DELETE",path,owner)
        check=note("owner_delete",status)
        require(status==(204 if platform=="ruxbase" else 200),"owner delete failed")
        if platform=="supabase":
            read_match(body,want,native)
        elif platform=="trailbase":
            require(body==b"deleted","native delete acknowledgement mismatch")
        require(scan()==[],"deleted row remains")
        check.update(status="PASS",latency_ms=ms)
        evidence["deleted"]=1
        status,body,_=call("GET",path,owner)
        require(hidden(status,body),"deleted record remains accessible")
        path=None
        require(time.monotonic()<=limit,"CRUD deadline exceeded")
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        if path is not None:
            # Only attempt cleanup for the exact independently identified row.
            # Preserve failures; never use an administrative mutation to pass.
            try:
                rows=scan()
                if len(rows)==1 and canonical(platform,rows[0])==want:
                    call("DELETE",path,owner)
            except (ValueError,OSError,TypeError,KeyError):
                pass
        evidence["cleanup"]="PASS" if scan()==[] else "FAIL"
        if evidence["cleanup"]!="PASS" or time.monotonic()>limit:
            evidence["status"]="INCOMPLETE"
        evidence["elapsed_seconds"]=time.monotonic()-start
    require(evidence["status"]=="DIAGNOSTIC_PASS","CRUD diagnostic incomplete")
    return evidence
