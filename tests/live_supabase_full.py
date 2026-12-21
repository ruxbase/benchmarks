"""Full default Supabase stack and Envoy HTTP diagnostic on isolated hosted CI."""
import argparse
from contextlib import nullcontext
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import re
import subprocess
import sys
import time
from unittest.mock import patch
import uuid
from urllib.parse import urlencode

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dataset
import live_fixture_scan
import fixture_admission
import phase03_topology as topology
import read_bench
import report
import runtime_inventory
import seed_supabase
import realtime_repeat
import storage_repeat
import supabase_storage
import sources
import strict_gateway
import crud_records
import mutation_repeat
import live_mixed
from live_supabase import cmd, persisted, point

PORT=18080
ORIGIN=f"http://127.0.0.1:{PORT}"
POSTS=4000
CAP=900
POOLER_NOFILE=100000  # upstream v2.10.2 image RLIMIT_NOFILE


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def private(path,content):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
        f.write(content)


def override_text():
    # Compose 2.24.4+ !override replaces ports, rather than merging lists.
    # Keep upstream networks, dependencies, healthchecks, images, entrypoints,
    # volumes and container names intact on the fresh isolated runner.
    lines=["services:"]
    for name in sorted(topology.EXPECTED):
        lines.extend([f"  {name}:",'    restart: "no"'])
        if name=="api-gw":
            lines.extend(["    ports: !override",f'      - "127.0.0.1:{PORT}:8000/tcp"'])
        else:
            lines.append("    ports: !reset []")
        if name=="supavisor":
            lines.extend(["    ulimits:",f"      nofile: {{soft: {POOLER_NOFILE}, hard: {POOLER_NOFILE}}}"])
    return "\n".join(lines)+"\n"


def validate_isolation(model,stack):
    stack=Path(stack).resolve()
    services=model["services"]
    require(set(services)==topology.EXPECTED,"full service inventory required")
    for name,svc in services.items():
        require(not svc.get("privileged") and not svc.get("devices") and not svc.get("device_requests"),
                "privileged or device service refused")
        require(not any(str(svc.get(k,"")).startswith(("host","container:","service:")) for k in
                        ("network_mode","pid","ipc")),"shared host namespace refused")
        ports=svc.get("ports",[])
        if name=="api-gw":
            require(len(ports)==1 and ports[0].get("host_ip")=="127.0.0.1" and
                    str(ports[0].get("published"))==str(PORT) and ports[0].get("target")==8000 and
                    ports[0].get("protocol","tcp")=="tcp","unexpected gateway publication")
        else:
            require(not ports,"backend host publication refused")
        require(svc.get("restart")=="no","unexpected restart policy")
        if name=="supavisor":
            require(svc.get("ulimits",{}).get("nofile")=={"soft":POOLER_NOFILE,"hard":POOLER_NOFILE},
                    "pooler image file-descriptor requirement not configured")
        for mount in svc.get("volumes",[]):
            require(isinstance(mount,dict),"unresolved volume declaration")
            if mount.get("type")=="bind":
                src=Path(mount["source"]).resolve()
                require(src.is_relative_to(stack) and src!=stack,"bind outside disposable upstream checkout")
            else:
                require(mount.get("type") in ("volume","tmpfs"),"unexpected mount type")
    require(all(not n.get("external") for n in model.get("networks",{}).values()) and
            all(not v.get("external") for v in model.get("volumes",{}).values()),"external network or volume refused")


STARTUP_PATTERNS={
    "IMAGE_PULL_OR_MANIFEST":r"manifest unknown|no matching manifest|pull access denied|failed to resolve reference|failed to pull",
    "REGISTRY_RATE_LIMIT":r"toomanyrequests|too many requests|rate limit",
    "DISK_EXHAUSTION":r"no space left on device",
    "PORT_BIND_CONFLICT":r"port is already allocated|address already in use",
    "CONTAINER_UNHEALTHY":r"container .* is unhealthy|dependency failed to start.*unhealthy",
    "CONTAINER_EXITED":r"container .* exited|dependency failed to start.*exit",
    "NETWORK_FAILURE":r"network .* not found|failed to create network|connection refused|i/o timeout|temporary failure in name resolution",
    "MOUNT_FAILURE":r"invalid mount config|error mounting|not a directory|mount denied",
    "PERMISSION_FAILURE":r"permission denied|operation not permitted",
}


def startup_categories(text):
    # Never return source text, daemon error strings, URL, host paths or credentials.
    return sorted(k for k,v in STARTUP_PATTERNS.items() if re.search(v,text,re.I))


def collect_startup_state(compose,stack):
    # Inspect only fixed fields. Do not collect healthcheck output, env or logs.
    states={name:{"state":"NOT_CREATED"} for name in sorted(topology.EXPECTED)}
    raw=cmd(compose+["ps","-a","--format","json"],stack,timeout=15)
    try:
        rows=json.loads(raw) if raw.strip() else []
    except ValueError:
        rows=[json.loads(line) for line in raw.splitlines() if line.strip()]
    if isinstance(rows,dict):
        rows=[rows]
    require(isinstance(rows,list) and len(rows)<=len(topology.EXPECTED),"unexpected startup inventory")
    seen=set()
    for row in rows:
        name=row["Service"]
        require(name in states and name not in seen,"unexpected startup service")
        seen.add(name)
        state=row.get("State","")
        health=row.get("Health","")
        code=row.get("ExitCode")
        states[name]={"state":state if state in ("running","created","exited","dead","restarting","paused","removing") else "UNKNOWN",
                      "health":health if health in ("healthy","unhealthy","starting") else "NOT_REPORTED",
                      "exit_code":code if type(code) is int and 0<=code<=255 else None}
        cid=row.get("ID","")
        if isinstance(cid,str) and re.fullmatch(r"[a-f0-9]{12,64}",cid):
            info=json.loads(cmd(["docker","inspect","--format",
                                 '{"oom":{{json .State.OOMKilled}},"restarts":{{json .RestartCount}}}',cid],
                                stack,timeout=10))
            require(type(info["oom"]) is bool and type(info["restarts"]) is int and info["restarts"]>=0,
                    "invalid startup process state")
            states[name].update(oom_killed=info["oom"],restart_count=info["restarts"])
    return states


POOLER_COMMAND='/app/bin/migrate && /app/bin/supavisor eval "$(cat /etc/pooler/pooler.exs)" && /app/bin/server'
POOLER_PATTERNS={
    "NOFILE_LIMIT_REQUESTED":r"Setting RLIMIT_NOFILE to 100000",
    "NOFILE_LIMIT_APPLY_FAILED":r"ulimit:.*(?:cannot modify limit|Operation not permitted|Invalid argument)",
    "BEAM_THREAD_FAILURE":r"Failed to create (?:dirty |aux )?(?:cpu |io )?(?:scheduler |aux )?thread",
    "RELEASE_BOOT_FAILURE":r"init terminating in do_boot|Failed to start Erlang|could not start kernel",
    "DB_AUTH_FAILURE":r"\b28P01\b|invalid_password|password authentication failed",
    "DB_CONNECTION_FAILURE":r"DBConnection\.ConnectionError|connection refused|\bECONNREFUSED\b|\bNXDOMAIN\b|could not translate host name",
    "DB_DATABASE_MISSING":r"\b3D000\b|invalid_catalog_name",
    "DB_SCHEMA_MISSING":r"\b3F000\b|invalid_schema_name",
    "DB_TABLE_MISSING":r"\b42P01\b|undefined_table",
    "DB_PRIVILEGE_FAILURE":r"\b42501\b|insufficient_privilege",
    "POSTGREX_ERROR":r"\bPostgrex\.Error\b",
    "ECTO_CHANGESET_ERROR":r"Ecto\.InvalidChangesetError|%Ecto\.Changeset<.*valid\?: false",
    "MATCH_ERROR":r"\bMatchError\b",
    "CONFIG_KEY_ERROR":r"SECRET_KEY_BASE is missing|VAULT_ENC_KEY is missing|invalid key size|bad key length",
    "SHELL_OR_FILE_ERROR":r"syntax error|command not found|No such file or directory|cannot open",
    "ERLANG_NODE_ERROR":r"could not start kernel pid|failed to start child: net_kernel|nodistribution",
    "MIGRATION_ERROR":r"migration.*failed|could not run migration|Ecto\.MigrationError",
    "MIGRATIONS_UP_TO_DATE":r"migrations already up|migrations are up to date",
}
POOLER_DB_FIELDS=("supavisor_schema","migration_table","tenants_table","users_table","supabase_admin_role","pgbouncer_role")
POOLER_DB_SQL="""SELECT
to_regnamespace('_supavisor') IS NOT NULL,
to_regclass('_supavisor.schema_migrations') IS NOT NULL,
to_regclass('_supavisor.tenants') IS NOT NULL,
to_regclass('_supavisor.users') IS NOT NULL,
EXISTS (SELECT 1 FROM pg_roles WHERE rolname='supabase_admin'),
EXISTS (SELECT 1 FROM pg_roles WHERE rolname='pgbouncer');"""


def pooler_log_evidence(raw):
    # The log may contain credentials; only fixed labels/counts can leave memory.
    require(isinstance(raw,str),"invalid pooler log")
    return {"categories":sorted(k for k,v in POOLER_PATTERNS.items() if re.search(v,raw,re.I)),
            "lines_examined":len(raw.splitlines())}


def pooler_command_state(command):
    if command==["/bin/sh","-c",POOLER_COMMAND]:
        return "EXPECTED_RUNTIME_COMMAND"
    if command==["/bin/sh","-c",POOLER_COMMAND.replace("$(cat",chr(36)+"$(cat")]:
        return "UNEXPANDED_COMPOSE_ESCAPE"
    return "UNEXPECTED_COMMAND"


def pooler_db_flags(raw):
    parts=raw.strip().split("|")
    require(len(parts)==len(POOLER_DB_FIELDS) and all(x in ("t","f") for x in parts),
            "invalid pooler database flag vector")
    return dict(zip(POOLER_DB_FIELDS,(x=="t" for x in parts)))


def capture_pooler_logs(compose,stack):
    # Compose may forward service stderr separately. Keep both streams in memory only.
    process=subprocess.run(compose+["logs","--no-color","--tail","160","supavisor"],
                           cwd=stack,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                           timeout=15,check=False)
    require(process.returncode==0,"pooler log capture failed")
    raw=process.stdout+"\n"+process.stderr
    require(len(raw)<=1024*1024,"pooler log too large")
    return pooler_log_evidence(raw)


def parse_nofile(raw):
    values=raw.split()
    require(values==[str(POOLER_NOFILE)]*2,"effective pooler nofile differs from upstream requirement")
    return {"soft":POOLER_NOFILE,"hard":POOLER_NOFILE}


def collect_pooler_failure(compose,stack):
    result={"status":"CAPTURED","log_status":"NOT_CAPTURED","command_status":"NOT_CAPTURED",
            "db_status":"NOT_CAPTURED"}
    try:
        result["log_evidence"]=capture_pooler_logs(compose,stack)
        result["log_status"]="CAPTURED"
    except (ValueError,OSError,TypeError,subprocess.SubprocessError):
        result["log_status"]="INCOMPLETE"
    try:
        cid=cmd(compose+["ps","-a","-q","supavisor"],stack,timeout=10).strip()
        require(re.fullmatch(r"[a-f0-9]{12,64}",cid) is not None,"invalid pooler identity")
        command=json.loads(cmd(["docker","inspect","--format","{{json .Config.Cmd}}",cid],stack,timeout=10))
        result["command_status"]=pooler_command_state(command)
    except (ValueError,OSError,TypeError,subprocess.SubprocessError):
        result["command_status"]="INCOMPLETE"
    try:
        raw=cmd(compose+["exec","-T","db","psql","-X","-q","-A","-t","-v","ON_ERROR_STOP=1",
                         "-U","postgres","-d","_supabase","-c","BEGIN READ ONLY; "+POOLER_DB_SQL+" COMMIT;"],
                stack,timeout=15)
        result["db_flags"]=pooler_db_flags(raw)
        result["db_status"]="CAPTURED"
    except (ValueError,OSError,TypeError,subprocess.SubprocessError):
        result["db_status"]="INCOMPLETE"
    if result["log_status"]!="CAPTURED" or result["command_status"]=="INCOMPLETE" or result["db_status"]!="CAPTURED":
        result["status"]="PARTIAL"
    return result


def start_full(compose,stack,evidence):
    evidence.update(status="INCOMPLETE",return_code=None,categories=[],services={})
    try:
        process=subprocess.run(compose+["up","-d","--wait","--wait-timeout","180"],cwd=stack,
                               stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=360,check=False)
        evidence["return_code"]=process.returncode
        evidence["categories"]=startup_categories(process.stderr+"\n"+process.stdout)
        require(process.returncode==0,"full stack startup failed")
    except subprocess.TimeoutExpired as exc:
        evidence["categories"]=["STARTUP_TIMEOUT"]
        raise
    finally:
        try:
            evidence["services"]=collect_startup_state(compose,stack)
        except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
            evidence["state_capture"]="INCOMPLETE"
        else:
            evidence["state_capture"]="CAPTURED"
            pooler=evidence["services"].get("supavisor",{})
            if pooler.get("state") in ("exited","dead") or pooler.get("health")=="unhealthy":
                try:
                    evidence["pooler_failure"]=collect_pooler_failure(compose,stack)
                except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
                    evidence["pooler_failure"]={"status":"INCOMPLETE"}
    require(evidence["state_capture"]=="CAPTURED" and
            set(evidence["services"])==topology.EXPECTED and
            all(x["state"]=="running" and x.get("health")=="healthy" for x in evidence["services"].values()),
            "full startup state incomplete")
    evidence["status"]="COMPOSE_WAIT_PASS"


def api(method,path,key,token=None,body=None,prefer=None):
    require(path.startswith(("/auth/v1/","/rest/v1/")),"unexpected gateway route")
    h={"Content-Type":"application/json","Accept":"application/json"}
    if key is not None:
        h["apikey"]=key
    if token is not None:
        h["Authorization"]="Bearer "+token
    if prefer:
        h["Prefer"]=prefer
    c=http.client.HTTPConnection("127.0.0.1",PORT,timeout=5)
    try:
        c.request(method,path,body=json.dumps(body).encode() if body is not None else None,headers=h)
        response=c.getresponse()
        raw=response.read(2*1024*1024+1)
        require(len(raw)<=2*1024*1024,"oversized response")
        return response.status,json.loads(raw) if raw and response.status in (200,201) else None
    finally:
        c.close()


def canonical_scan(stack,compose,manifest):
    counts={}
    for table in dataset.TABLES:
        cols=[c for c in seed_supabase.COLUMNS[table] if c!="auth_id"]
        sql="SELECT row_to_json(q) FROM (SELECT "+",".join(cols)+" FROM public.bench_"+table+" ORDER BY id) q;"
        actual=[json.loads(x) for x in persisted(stack,compose,sql).splitlines() if x]
        require(actual==list(dataset.rows(table,manifest["post_count"],manifest["seed"])),"canonical scan mismatch")
        counts[table]=len(actual)
    return counts


def timed(out,fixture,manifest,token,anon,evidence):
    profiles=dataset.load_profiles()
    profiles=dict(profiles,dataset_rows=dict(profiles["dataset_rows"],small=POSTS))
    evidence.update(status="INCOMPLETE",ranked_ready=False,topology="official_envoy_gateway",
                    rate=10,seconds_per_trial=10,trials=[])
    start=time.monotonic()
    with patch.object(dataset,"load_profiles",return_value=profiles),patch.dict(os.environ,
            {"BENCH_USER_TOKEN":token,"BENCH_SUPABASE_ANON_KEY":anon}):
        require(dataset.verify(fixture)==manifest,"fixture mismatch")
        for mode in ("read","query"):
            require(time.monotonic()-start<=75,"gateway smoke budget exhausted")
            folder=out/mode
            item={"mode":mode,"status":"INCOMPLETE"}
            evidence["trials"].append(item)
            rc=read_bench.run("supabase",ORIGIN,fixture,0,10,10,1,True,mode=mode,output=folder)
            path=folder/"receipt.json"
            group,rows=report.extract(path)
            raw=json.loads(path.read_text())
            require(group["platform"]=="supabase" and group["mode"]==mode and group["topology"]=="native_api"
                    and group["rate"]==10 and group["seconds"]==10 and raw["fixture"]==manifest
                    and len(rows)==1,"gateway trial identity mismatch")
            row=rows[0]
            plan=(folder/"plan.json").read_bytes()
            planned=json.loads(plan)
            require(planned["origin"]==ORIGIN and hashlib.sha256(plan).hexdigest()==raw["plan_sha256"],
                    "gateway plan identity mismatch")
            summary=(folder/"trial-1.json").read_bytes()
            measured=read_bench.validate_summary(json.loads(summary),10,10)
            require(measured["counts"]==raw["trials"][0]["counts"] and
                    measured["latency_ms"]==raw["trials"][0]["latency_ms"] and
                    measured.get("failure_counts")==raw["trials"][0].get("failure_counts"),"gateway raw measurement mismatch")
            counts=measured["counts"]
            item.update(exit_code=rc,counts=counts,latency_ms=measured["latency_ms"],
                        receipt_sha256=row["receipt_sha256"],summary_sha256=hashlib.sha256(summary).hexdigest(),
                        plan_sha256=raw["plan_sha256"])
            require(rc==0 and row["status"]=="DIAGNOSTIC_PASS" and not counts["invalid"] and not counts["dropped"],
                    "gateway timed trial failed")
            if "aligned_resources" in raw["trials"][0]:
                item["aligned_resources"]=raw["trials"][0]["aligned_resources"]
            item["status"]="DIAGNOSTIC_PASS"
    evidence["elapsed_seconds"]=time.monotonic()-start
    require(evidence["elapsed_seconds"]<=120,"gateway smoke cap exceeded")
    evidence["status"]="DIAGNOSTIC_PASS"


def gateway_ladder(out,fixture,manifest,token,anon,evidence):
    import stress
    import live_timed
    profiles=dataset.load_profiles()
    profiles=dict(profiles,dataset_rows=dict(profiles["dataset_rows"],small=POSTS))
    deadline=time.monotonic()+stress.CAP
    evidence.update(status="INCOMPLETE",ranked_ready=False,topology="official_envoy_gateway")
    with patch.object(dataset,"load_profiles",return_value=profiles),patch.dict(os.environ,
            {"BENCH_USER_TOKEN":token,"BENCH_SUPABASE_ANON_KEY":anon}):
        require(dataset.verify(fixture)==manifest,"gateway ladder fixture mismatch")
        def stage(rate,folder,stage_deadline):
            require(stage_deadline-time.monotonic()>=45,"insufficient gateway stage budget")
            rc=read_bench.run("supabase",ORIGIN,fixture,0,rate,stress.SECONDS,1,True,mode="read",
                              output=folder,ci_gateway_read=True)
            return ("COMPLETED" if rc==0 else "FAIL"),rc
        ladder=stress.run("supabase",ORIGIN,fixture,out/"gateway-ladder",confirmed=True,stage_runner=stage,
                          topology="official_envoy_gateway")
        evidence["ladder"]=ladder
        if ladder["status"] in ("DIAGNOSTIC_PASS","LIMIT_OBSERVED"):
            evidence["status"]=ladder["status"]
        else:
            evidence["post_limit_verification"]={}
            live_timed.verify_after_availability_failure(ladder,stage,out/"gateway-post-limit",
                "supabase",manifest,"official_envoy_gateway",deadline,evidence["post_limit_verification"])
            evidence["status"]="OBSERVED_AVAILABILITY_FAILURE"
        require(time.monotonic()<=deadline,"gateway ladder accounting deadline exceeded")


def run(source,out,medium_seed_only=False):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    require(not cmd(["docker","ps","-aq"]).strip() and not cmd(["docker","volume","ls","-q"]).strip(),
            "empty disposable Docker host required")
    source=Path(source).resolve(strict=True)
    pin=sources.verify_source("supabase",source)
    stack=source/"docker"
    require(not (stack/".env").exists() and not (stack/"volumes/db/data").exists(),"fresh source required")
    out=Path(out).resolve()
    out.mkdir(mode=0o700,exist_ok=False)
    started=time.monotonic()
    project="rbbench-supa-full-"+secrets.token_hex(5)
    result={"kind":"SUPABASE_FULL_DEFAULT_GATEWAY_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,
            "source_commit":pin["commit"],"source_tree":pin["tree"],"cap_seconds":CAP,
            "full_topology_runtime_verified":False,"gateway_http_verified":False,
            "gateway_realtime_verified":False,"gateway_storage_verified":False,
            "resource_equivalence":"NOT_ESTABLISHED","registry_digests_verified":False,
            "optional_overlays":"NOT_REVIEWED","cleanup":"NOT_RUN"}
    if medium_seed_only:
        result.update(kind="SUPABASE_MEDIUM_NATIVE_SEED",timed_workloads="NOT_RUN",fixture_profile="medium")
    stage="generate private config"
    compose=None
    try:
        env=stack/".env"
        template=(stack/".env.example").read_text()
        for name,value in {"SUPABASE_PUBLIC_URL":ORIGIN,"API_EXTERNAL_URL":ORIGIN+"/auth/v1",
                           "DISABLE_SIGNUP":"true","ENABLE_PHONE_SIGNUP":"false"}.items():
            lines=template.splitlines()
            require(sum(x.startswith(name+"=") for x in lines)==1,"unexpected env template")
            template="\n".join(name+"="+value if x.startswith(name+"=") else x for x in lines)+"\n"
        private(env,template)
        cmd(["sh","utils/generate-keys.sh","--update-env"],stack,timeout=30)
        values=dict(line.split("=",1) for line in env.read_text().splitlines()
                    if line and not line.startswith("#") and "=" in line)
        anon=values["ANON_KEY"]; service=values["SERVICE_ROLE_KEY"]
        require(anon and service and anon!=service,"invalid generated keys")
        base=["docker","compose","-p",project,"--env-file",str(env),"-f",str(stack/"docker-compose.yml")]
        original=json.loads(cmd(base+["config","--format","json"],stack))
        result["source_inventory"]=topology.inspect_supabase(original,pin,sorted(topology.SUBSET))
        override=out/"isolation.override.yml"
        private(override,override_text())
        candidate=base+["-f",str(override)]
        stage="verify isolated full official topology"
        model=json.loads(cmd(candidate+["config","--format","json"],stack))
        result["effective_source_inventory"]=topology.inspect_supabase(model,pin,sorted(topology.SUBSET))
        validate_isolation(model,stack)
        import platform_envelope
        if medium_seed_only:
            live_fixture_scan.guard_medium(platform_envelope.enabled())
        if platform_envelope.enabled():
            resource_override=out/"resource.override.yml"
            private(resource_override,platform_envelope.overlay(model,"supabase"))
            candidate=candidate+["-f",str(resource_override)]
            effective=json.loads(cmd(candidate+["config","--format","json"],stack))
            platform_envelope.verify_model(model,effective,"supabase")
            validate_isolation(effective,stack)
            model=effective
        compose=candidate
        stage="start all eleven official default services"
        setup=time.monotonic()
        result["startup"]={}
        start_full(compose,stack,result["startup"])
        result["setup_seconds"]=time.monotonic()-setup
        stage="verify effective upstream pooler file descriptor requirement"
        result["pooler_nofile"]=parse_nofile(cmd(compose+["exec","-T","supavisor","/bin/sh","-c","ulimit -Sn; ulimit -Hn"],stack,timeout=10))
        stage="capture full runtime identity before gateway probes"
        result["runtime_before"]={}
        runtime_inventory.observe_ci("supabase",project,ORIGIN,model["services"],out/"runtime-before",result["runtime_before"])
        require(set(result["runtime_before"]["inventory"]["services"])==topology.EXPECTED,"runtime service membership mismatch")
        if platform_envelope.enabled():
            import aligned_native
            aligned_native.bind(result["runtime_before"]["shared_envelope"],out/"workflow-resources")
        stage="seed synthetic accounts through gateway"
        with (nullcontext() if medium_seed_only else patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":POSTS}})):
            manifest=dataset.generate(out/"fixture","medium" if medium_seed_only else "small",42)
            require(dataset.verify(out/"fixture")==manifest,"canonical fixture invalid")
            result["fixture"]=manifest
            if medium_seed_only: fixture_admission.scope(manifest)
            users=list(dataset.rows("users",manifest["post_count"],42))
            mapping={};passwords={}
            for u in users:
                password=secrets.token_urlsafe(24)
                code,body=api("POST","/auth/v1/admin/users",service,service,
                              {"email":u["email"],"password":password,"email_confirm":True})
                require(code in (200,201) and body["email"]==u["email"],"gateway account setup failed")
                mapping[u["id"]]=str(uuid.UUID(body["id"]))
                passwords[u["id"]]=password
            private(out/"map.private.json",json.dumps(mapping))
            seed_supabase.export_sql(out/"fixture",out/"map.private.json",out/"fixture.private.sql",True)
        stage="import canonical fixture"
        if medium_seed_only:
            cmd(compose+["exec","-T","db","psql","-X","-q","-v","ON_ERROR_STOP=1","-U","postgres","-d","postgres"],
                stack,timeout=150,input=(out/"fixture.private.sql").read_text())
            result["persisted_before"]=live_fixture_scan.postgres_scan(lambda sql:persisted(stack,compose,sql),manifest,mapping)
            result["verified_rows"]={t:v["rows"] for t,v in result["persisted_before"].items()}
        else:
            persisted(stack,compose,(out/"fixture.private.sql").read_text())
            result["verified_rows"]=canonical_scan(stack,compose,manifest)
        stage="gateway ordinary login and tenant probes"
        tokens=[]
        for i in (0,2):
            u=users[i]
            code,body=api("POST","/auth/v1/token?grant_type=password",anon,body={"email":u["email"],"password":passwords[u["id"]]})
            require(code==200 and body["user"]["id"]==mapping[u["id"]],"gateway ordinary login failed")
            tokens.append(body["access_token"])
        require(len(set(tokens+[anon,service]))==4,"ordinary identity mismatch")
        posts=list(dataset.rows("posts",manifest["post_count"],42))
        a,b=posts[:2]
        path=lambda row:"/rest/v1"+point(row)
        for own,other,token in ((a,b,tokens[0]),(b,a,tokens[1])):
            require(api("GET",path(own),anon,token)==(200,[own]),"gateway owner read mismatch")
            require(api("GET",path(other),anon,token)==(200,[]),"gateway foreign read exposed")
        require(api("GET",path(a),anon)==(200,[]),"gateway anonymous read exposed")
        code,_=api("GET",path(a),None)
        require(code in (401,403),"gateway missing key not rejected")
        code,_=api("GET",path(a),"invalid-synthetic-key")
        require(code in (401,403),"gateway invalid key not rejected")
        own=[r for r in posts if r["tenant_id"]==a["tenant_id"]]
        for threshold in (0,250000,500000,750000):
            want=sorted((r for r in own if r["n"]>=threshold),key=lambda r:(r["n"],r["id"]))[:10]
            query="/rest/v1/bench_posts?"+urlencode({"n":"gte."+str(threshold),"order":"n.asc,id.asc","limit":10,"select":",".join(a)})
            require(api("GET",query,anon,tokens[0])==(200,want),"gateway ordered query mismatch")
        result["gateway_probes"]={"ordinary_logins":2,"owner_reads":2,"foreign_reads_denied":2,
                                  "anonymous_denied":1,"missing_key_denied":1,"invalid_key_denied":1,"ordered_queries":4}
        stage="gateway ordinary update and restore"
        require(api("PATCH",path(b),anon,tokens[0],{"title":"Forbidden"},"return=representation")==(200,[]),
                "gateway foreign mutation accepted")
        changed=dict(a,title="Gateway diagnostic")
        require(api("PATCH",path(a),anon,tokens[0],{"title":changed["title"]},"return=representation")==(200,[changed]),
                "gateway owner mutation failed")
        require(api("GET",path(a),anon,tokens[0])==(200,[changed]),"gateway persisted readback failed")
        require(api("PATCH",path(a),anon,tokens[0],{"title":a["title"]},"return=representation")==(200,[a]),
                "gateway restore failed")
        require(api("GET",path(b),anon,tokens[1])==(200,[b]),"gateway foreign record changed")
        if not medium_seed_only:
            result["restored_rows"]=canonical_scan(stack,compose,manifest)
        if not medium_seed_only:
            stage="gateway ordinary authentication concurrency"
            import auth_load
            result["gateway_auth_concurrency"]={}
            auth_load.run("supabase",ORIGIN,manifest,{u["id"]:{"email":u["email"],"password":passwords[u["id"]]} for u in users},
                          result["gateway_auth_concurrency"],anon_key=anon)
            stage="gateway timed read and query"
            result["timed"]={}
            timed(out,out/"fixture",manifest,tokens[0],anon,result["timed"])
            stage="gateway peer ordinary login"
            peer=users[1]
            code,body=api("POST","/auth/v1/token?grant_type=password",anon,
                          body={"email":peer["email"],"password":passwords[peer["id"]]})
            require(code==200 and body["user"]["id"]==mapping[peer["id"]],"gateway peer login failed")
            peer_token=body["access_token"]
            require(len(set(tokens+[peer_token,anon,service]))==5,"gateway peer identity mismatch")
            stage="gateway strict ordinary update authorization"
            peer_row=posts[100]
            def policy_snapshot():
                sql="SELECT row_to_json(q) FROM (SELECT "+",".join(seed_supabase.COLUMNS["posts"])+" FROM public.bench_posts WHERE id IN ("+",".join("'"+x["id"]+"'" for x in (a,b,peer_row))+") ORDER BY id) q;"
                return [json.loads(line) for line in persisted(stack,compose,sql).splitlines() if line]
            result["gateway_strict_policy"]={}
            strict_gateway.run(api,policy_snapshot,a,b,peer_row,[tokens[0],peer_token,tokens[1]],anon,result["gateway_strict_policy"])
            require(canonical_scan(stack,compose,manifest)==result["verified_rows"],"strict policy changed canonical fixture")
            stage="gateway repeated ordinary CRUD lifecycle"
            persisted(stack,compose,crud_records.PG_SCHEMA)
            def scan_crud():
                return [json.loads(line) for line in persisted(stack,compose,"SELECT row_to_json(q) FROM public.bench_crud q ORDER BY id;").splitlines() if line]
            result["gateway_crud"]={}
            mutation_repeat.repeat_crud("supabase",ORIGIN,[tokens[0],peer_token,tokens[1]],scan_crud,result["gateway_crud"],anon_key=anon,gateway=True)
            require(result["gateway_crud"]["topology"]=="official_envoy_gateway" and scan_crud()==[],"gateway CRUD scope mismatch")
            stage="gateway repeated timed ordinary 80/20 mixed workload"
            result["gateway_mixed"]={}
            def verify_mixed_posts():
                counts=canonical_scan(stack,compose,manifest)
                require(counts==result["verified_rows"],"gateway mixed fixture changed")
                return counts["posts"]
            live_mixed.run("supabase",ORIGIN,out/"fixture",manifest,tokens[0],out/"gateway-mixed",
                           result["gateway_mixed"],verify_mixed_posts,anon_key=anon,gateway=True)
            require(result["gateway_mixed"]["topology"]=="official_envoy_gateway","gateway mixed route mismatch")
            stage="gateway Realtime exact repeated delivery"
            persisted(stack,compose,"ALTER PUBLICATION supabase_realtime ADD TABLE public.bench_posts;")
            payload={"rows":[a,b],"tokens":[tokens[0],peer_token,tokens[1]],"anon":anon,
                     "topology":"official_envoy_gateway"}
            script=Path(__file__).resolve().parents[1]/"workloads/supabase-realtime.mjs"
            result["gateway_realtime"]={}
            def realtime_round(receipt,deadline):
                realtime_repeat.node_round(script,payload,receipt,deadline,85)
                require(receipt.get("topology")=="official_envoy_gateway","Realtime route evidence mismatch")
            realtime_repeat.run("supabase",realtime_round,result["gateway_realtime"])
            require(canonical_scan(stack,compose,manifest)==result["verified_rows"],"Realtime restoration mismatch")
            result["gateway_realtime_verified"]=True
            stage="gateway protected Storage repeated lifecycle"
            result["gateway_storage"]={}
            def storage_round(receipt,deadline):
                supabase_storage.probe(service,anon,tokens[0],peer_token,tokens[1],
                    mapping[users[0]["id"]],users[0]["tenant_id"],users[2]["tenant_id"],
                    lambda sql:persisted(stack,compose,sql),receipt,gateway=True)
                require(receipt.get("topology")=="official_envoy_gateway","Storage route evidence mismatch")
            storage_repeat.run("supabase",storage_round,result["gateway_storage"])
            result["gateway_storage_verified"]=True
            stage="gateway bounded read stress ladder"
            result["gateway_stress"]={}
            gateway_ladder(out,out/"fixture",manifest,tokens[0],anon,result["gateway_stress"])
        stage="verify final canonical rows and service identities"
        if medium_seed_only:
            result["persisted_after"]=live_fixture_scan.postgres_scan(lambda sql:persisted(stack,compose,sql),manifest,mapping)
            require(result["persisted_after"]==result["persisted_before"]==manifest["tables"],"medium fixture content mismatch")
            result["native_fixture_content_verified"]=True
        else:
            require(canonical_scan(stack,compose,manifest)==result["verified_rows"],"final row scan mismatch")
        result["runtime_after"]={}
        runtime_inventory.observe_ci("supabase",project,ORIGIN,model["services"],out/"runtime-after",result["runtime_after"])
        before=result["runtime_before"]["inventory"]["services"]
        after=result["runtime_after"]["inventory"]["services"]
        require(before==after and result["runtime_before"].get("registry_runtime_binding")==
                result["runtime_after"].get("registry_runtime_binding"),"full topology changed during gateway checks")
        require(time.monotonic()-started<=CAP,"full diagnostic cap exceeded")
        if platform_envelope.enabled():
            platform_envelope.check_continuity(result["runtime_before"]["shared_envelope"],
                                               result["runtime_after"]["shared_envelope"])
            result["shared_envelope_pre_post_match"]=True
        result.update(status="DIAGNOSTIC_PASS",full_topology_runtime_verified=True,gateway_http_verified=True)
    except (ValueError,OSError,KeyError,TypeError,AttributeError,subprocess.SubprocessError,http.client.HTTPException) as e:
        result.update(failed_stage=stage,failure_class=type(e).__name__)
    finally:
        if compose is not None:
            try:
                cmd(compose+["down","--volumes","--remove-orphans"],stack,timeout=60)
                require(not cmd(["docker","ps","-aq","--filter","label=com.docker.compose.project="+project]).strip(),
                        "project containers remain")
                result["cleanup"]="PASS"
            except (ValueError,OSError,subprocess.SubprocessError):
                result.update(cleanup="FAIL",status="INCOMPLETE")
        result["elapsed_seconds"]=time.monotonic()-started
        if result["elapsed_seconds"]>CAP:
            result["status"]="INCOMPLETE"
        private(out/"receipt.json",json.dumps(result,indent=2,allow_nan=False)+"\n")
        print(json.dumps(result,indent=2,allow_nan=False))
    return 0 if result["status"]=="DIAGNOSTIC_PASS" else 2


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--confirm-disposable",action="store_true")
    p.add_argument("--medium-seed-only",action="store_true")
    a=p.parse_args()
    if not a.confirm_disposable:
        raise SystemExit(2)
    raise SystemExit(run(a.source,a.out,a.medium_seed_only))
