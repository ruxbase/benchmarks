"""Official Appwrite 2.8.0 installer and API diagnostic on a fresh hosted CI runner.

Never run on a shared Docker host. No development env, no security relaxation,
no service exclusion. Installation/setup is not a measurement.
"""
import argparse
from contextlib import nullcontext
import copy
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import re
import stat
import subprocess
import sys
import time
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dataset
import registry_provenance
import runtime_inventory
import seed_appwrite as app

PROJECT="rbbench-appwrite-ci"
ORIGIN="http://127.0.0.1:18080"
PORT=18080
IMAGE="appwrite/appwrite:2.8.0"
SCOPES=["health.read","users.read","users.write","databases.read","databases.write",
        "tables.read","tables.write","columns.read","columns.write","indexes.read",
        "indexes.write","rows.read","rows.write","buckets.read","buckets.write","files.read","files.write"]
DOCKER=["docker","--host","unix:///var/run/docker.sock"]


def check(ok,reason):
    if not ok:
        raise ValueError(reason)


def cmd(args,timeout=30,cwd=None):
    p=subprocess.run(args,cwd=cwd,text=True,capture_output=True,timeout=timeout,check=False)
    if p.returncode:
        raise ValueError("command failed: "+args[0]+" (exit "+str(p.returncode)+")")
    return p.stdout


def installer_args(folder):
    return DOCKER+["run","--rm","--name",PROJECT+"-installer",
                   "-e","DO_NOT_TRACK=1","-e","_APP_VERSION=2.8.0","-v","/var/run/docker.sock:/var/run/docker.sock",
                   "-v",str(folder)+":/usr/src/code/appwrite:rw","--entrypoint","install",IMAGE,
                   "--interactive=N","--no-start=true","--database=postgresql","--topology=combined",
                   "--http-port=127.0.0.1:18080","--https-port=127.0.0.1:18443","--domain=localhost"]


GENERATED_FILES=(".env","docker-compose.yml","clickhouse-config.xml","clickhouse-init.sh")


def prepare_generated_files(folder):
    """Transfer only installer outputs to the private runner user.

    Official installer runs as container root. Do not chmod/chown the
    checkout, Docker socket, or any service volumes.
    """
    folder=Path(folder)
    root=folder.lstat()
    check(stat.S_ISDIR(root.st_mode) and root.st_uid==os.getuid()
          and stat.S_IMODE(root.st_mode)==0o700,"private installer directory required")
    paths=[folder/name for name in GENERATED_FILES]
    for path in paths:
        info=path.lstat()
        check(stat.S_ISREG(info.st_mode) and info.st_nlink==1,"unsafe generated file")
        check(info.st_uid in (0,os.getuid()),"unexpected generated owner")
    foreign=[str(path) for path in paths if path.lstat().st_uid!=os.getuid()]
    if foreign:
        cmd(["sudo","-n","chown","--no-dereference",f"{os.getuid()}:{os.getgid()}","--",*foreign],timeout=10)
    for path in paths:
        info=path.lstat()
        check(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.getuid(),
              "generated file ownership verification failed")
    (folder/".env").chmod(0o600)
    return {"files_verified":len(paths),"ownership_transfers":len(foreign),"env_mode":"0600"}


# All four Traefik publications in the pinned upstream docker-compose.yml.
GATEWAY_PORTS={("traefik","18080","80"),("traefik","18443","443"),
               ("traefik","18883","8883"),("traefik","18084","8084")}
MQTT_ENV={"_APP_MQTT_PORT":"127.0.0.1:18883",
          "_APP_MQTT_WSS_PORT":"127.0.0.1:18084"}


def bind_mqtt_loopback(folder):
    """Keep the complete official topology, restricting only host publications."""
    env=Path(folder)/".env"
    info=env.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.getuid()
          and stat.S_IMODE(info.st_mode)==0o600,"private installer env required")
    raw=env.read_text()
    for name,value in MQTT_ENV.items():
        pattern=r"(?m)^"+re.escape(name)+r"=.*$"
        count=len(re.findall(pattern,raw))
        check(count<=1,"duplicate MQTT port setting")
        if count:
            raw=re.sub(pattern,lambda _:name+"="+value,raw)
        else:
            raw=raw.rstrip("\n")+"\n"+name+"="+value+"\n"
    env.write_text(raw)
    return {"mqtt_tls":"127.0.0.1:18883","mqtt_wss":"127.0.0.1:18084"}


COMPOSE_CHECKS=("official service inventory absent","official image tag mismatch",
                "unexpected DB adapter","nonproduction configuration refused",
                "host networking refused","non-loopback published port","unexpected gateway port inventory")


def compose_checks(model):
    services=model.get("services")
    inventory=isinstance(services,dict) and "appwrite" in services and "traefik" in services
    if not inventory:
        return dict.fromkeys(COMPOSE_CHECKS,False)
    app=services["appwrite"]
    env=app.get("environment",{})
    ports=[]
    loopback=True
    for name,service in services.items():
        for p in service.get("ports",[]):
            if not isinstance(p,dict) or p.get("host_ip")!="127.0.0.1" or p.get("protocol","tcp")!="tcp":
                loopback=False
                continue
            ports.append((name,str(p.get("published")),str(p.get("target"))))
    return dict(zip(COMPOSE_CHECKS,(
        True,app.get("image")==IMAGE,env.get("_APP_DB_ADAPTER")=="postgresql",
        env.get("_APP_ENV")=="production",
        all(s.get("network_mode")!="host" for s in services.values()),loopback,
        set(ports)==GATEWAY_PORTS and len(ports)==len(GATEWAY_PORTS))))


def validate_compose(model):
    for reason,passed in compose_checks(model).items():
        check(passed,reason)
    return {name:{"image":s.get("image")} for name,s in model["services"].items()}


def pin_gateway_image(model):
    """Request the admitted digest instead of the floating gateway tag.

    The registry republishes traefik:3.8 in place. Fail closed if the
    installer asks for anything but the reference that was admitted.
    """
    row=registry_provenance.load_chain_candidate()["services"]["appwrite/traefik"]
    upstream,pinned=row["requested_image"],runtime_inventory.admitted_pin(row)
    check(model["services"]["traefik"].get("image")==upstream,"upstream gateway image reference changed")
    expected=copy.deepcopy(model)
    expected["services"]["traefik"]["image"]=pinned
    overlay="services:\n  traefik:\n    image: "+pinned+"\n"
    return overlay,expected,{"traefik":{"upstream":upstream,"pinned":pinned}}


def bootstrap(port=PORT,project_id=PROJECT):
    # Pinned upstream ProjectCustom.php uses a console account/session, team,
    # project, scoped project API key and localhost platform.
    client=app.Client(port,"console",90)
    email="benchmark-admin@example.invalid"
    password=secrets.token_urlsafe(30)
    admin=app.ok(client,"POST","/v1/account",(201,),{"userId":"rbbench-admin","email":email,"password":password,"name":"Benchmark Admin"})
    check(admin.get("$id")=="rbbench-admin","console account mismatch")
    status,body,headers=client.request("POST","/v1/account/sessions/email",{"email":email,"password":password})
    check(status==201 and isinstance(body,dict) and body.get("userId")=="rbbench-admin","console login failed")
    cookie=app.session_cookie(headers,"console")
    try:
        team=app.ok(client,"POST","/v1/teams",(200,201),{"teamId":"rbbench-team","name":"Benchmark Team"},cookie=cookie)
        check(team.get("$id")=="rbbench-team","console team mismatch")
        project=app.ok(client,"POST","/v1/projects",(201,),{"projectId":project_id,"name":"Benchmark","teamId":team["$id"]},cookie=cookie)
        check(project.get("$id")==project_id,"console project mismatch")
        # Legacy project-scoped route used by the pinned upstream E2E fixture.
        key=app.ok(client,"POST","/v1/projects/"+project_id+"/keys",(201,),
                   {"keyId":"rbbench-setup","name":"Disposable setup","scopes":SCOPES+["platforms.write"]},cookie=cookie)
        secret=key.get("secret")
        check(isinstance(secret,str) and bool(secret),"setup key missing")
        scoped=app.Client(port,project_id,60)
        platform=app.ok(scoped,"POST","/v1/project/platforms/web",(201,),
                        {"platformId":"bench-web","name":"Benchmark local","hostname":"localhost"},key=secret)
        check(platform.get("hostname")=="localhost","localhost platform mismatch")
        return secret
    finally:
        status,_,_=client.request("DELETE","/v1/account/sessions/current",cookie=cookie)
        check(status==204,"console session cleanup failed")


def run(out,medium_seed_only=False):
    check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
          "fresh GitHub-hosted runner required")
    check(not cmd(DOCKER+["ps","-aq"]).strip(),"Docker host must have no existing containers")
    out=Path(out).resolve()
    out.mkdir(mode=0o700,exist_ok=False)
    folder=out/"appwrite"
    folder.mkdir(mode=0o700)
    result={"kind":"OFFICIAL_APPWRITE_LIVE_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,
            "release":"2.8.0","database":"postgresql","topology":"official combined",
            "source_commit":"24e14b4b584fcd0c765b469f4d6b605fe260b316"}
    stage="official installer generate"
    compose=None
    start=time.monotonic()
    try:
        cmd(installer_args(folder),timeout=110)
        stage="prepare private installer outputs"
        result["generated_files"]=prepare_generated_files(folder)
        stage="restrict MQTT host publications"
        result["mqtt_bindings"]=bind_mqtt_loopback(folder)
        stage="validate official generated compose"
        compose=DOCKER+["compose","-p",PROJECT,"--env-file",str(folder/".env"),"-f",str(folder/"docker-compose.yml")]
        model=json.loads(cmd(compose+["config","--format","json"],cwd=folder))
        result["compose_checks"]={name:passed for name,passed in compose_checks(model).items()}
        result["declared_services"]=validate_compose(model)
        result["compose_sha256"]=hashlib.sha256((folder/"docker-compose.yml").read_bytes()).hexdigest()
        stage="pin admitted gateway image"
        overlay,expected,result["image_pins"]=pin_gateway_image(model)
        image_override=out/"image.override.yml"
        image_override.write_text(overlay)
        compose=compose+["-f",str(image_override)]
        model=json.loads(cmd(compose+["config","--format","json"],cwd=folder))
        check(model==expected,"unexpected gateway image pin delta")
        result["declared_services"]=validate_compose(model)
        import platform_envelope
        if medium_seed_only:
            import live_fixture_scan
            live_fixture_scan.guard_medium(platform_envelope.enabled())
            result.update(kind="APPWRITE_MEDIUM_NATIVE_SEED",timed_workloads="NOT_RUN")
        if platform_envelope.enabled():
            resource_override=out/"resource.override.yml"
            with os.fdopen(os.open(resource_override,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as handle:
                handle.write(platform_envelope.overlay(model,"appwrite"))
            compose=compose+["-f",str(resource_override)]
            effective=json.loads(cmd(compose+["config","--format","json"],cwd=folder))
            platform_envelope.verify_model(model,effective,"appwrite")
            validate_compose(effective)
            model=effective
        stage="start official full topology"
        cmd(compose+["up","-d"],timeout=300,cwd=folder)
        deadline=time.monotonic()+90
        while time.monotonic()<deadline:
            try:
                c=app.Client(PORT,"console",5)
                status,body,_=c.request("GET","/v1/health/version")
                if status==200 and isinstance(body,dict) and body.get("version")==app.RELEASE:
                    break
            except (ValueError,OSError,http.client.HTTPException):
                pass
            time.sleep(2)
        else:
            raise ValueError("official API readiness deadline exceeded")
        app.guard(ORIGIN,PROJECT,PROJECT)
        result["setup_elapsed_seconds"]=round(time.monotonic()-start,3)
        if platform_envelope.enabled():
            stage="capture actual shared envelope before workload"
            result["shared_envelope_before"]=platform_envelope.capture("appwrite",PROJECT)
            import aligned_native
            aligned_native.bind(result["shared_envelope_before"],out/"workflow-resources")
        stage="console project and scoped key"
        secret=bootstrap()
        stage="native synthetic account and row probes"
        with (nullcontext() if medium_seed_only else patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":200}})):
            manifest=dataset.generate(out/"fixture","medium" if medium_seed_only else "small",42)
            dataset.verify(out/"fixture")
        result["fixture"]=manifest
        result["seed"]={"kind":"LIVE_APPWRITE_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False}
        if medium_seed_only:
            import runtime_inventory
            result["runtime_before"]={}
            runtime_inventory.observe_ci("appwrite",PROJECT,ORIGIN,model["services"],out/"runtime-before",result["runtime_before"])
            result["seed"]["setup_budget_seconds"]=1200
            app.seed(app.Client(PORT,PROJECT,1200),manifest,secret,result["seed"],medium_seed_only=True)
        else:
            app.seed(app.Client(PORT,PROJECT,840),manifest,secret,result["seed"],write_contract=True,realtime=True,storage=True,auth_concurrency=True,pagination=True,timed_fixture=out/"fixture")
        check(result["seed"]["status"]=="DIAGNOSTIC_PASS","native seed or session cleanup failed")
        stage="runtime image identity observation"
        import runtime_inventory
        result["runtime_observation"]={}
        runtime_inventory.observe_ci("appwrite",PROJECT,ORIGIN,model["services"],out/"runtime",result["runtime_observation"])
        if medium_seed_only:
            before=result["runtime_before"]["inventory"]["services"]
            after=result["runtime_observation"]["inventory"]["services"]
            check(set(before)==set(after) and all(before[k]["container_id"]==after[k]["container_id"] and before[k]["image_id"]==after[k]["image_id"] for k in before),"runtime membership changed")
            check(result["seed"].get("native_fixture_content_verified") is True,"missing medium fixture verification")
            result["native_fixture_content_verified"]=True
        if platform_envelope.enabled():
            platform_envelope.check_continuity(result["shared_envelope_before"],result["runtime_observation"]["shared_envelope"])
            result["shared_envelope_pre_post_match"]=True
        result["status"]="DIAGNOSTIC_PASS"
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError,http.client.HTTPException) as e:
        result["failed_stage"]=stage
        result["failure_class"]=type(e).__name__
        if isinstance(e,OSError):
            result["failure_errno"]=e.errno
        if type(e) is ValueError and str(e) in (*COMPOSE_CHECKS,"private installer directory required","unsafe generated file","unexpected generated owner","generated file ownership verification failed","private installer env required","duplicate MQTT port setting","official API readiness deadline exceeded",
                                                  "upstream gateway image reference changed","unexpected gateway image pin delta"):
            result["failure_reason"]=str(e)
        # Only fixed assertions/status, never raw process output or API bodies.
        if type(e) is ValueError and str(e).startswith(("command failed: docker","command failed: sudo","GET request failed","POST request failed","PATCH request failed")):
            result["failure_reason"]=str(e)
    finally:
        if compose is not None:
            try:
                cmd(compose+["down","--volumes"],timeout=45,cwd=folder)
                result["cleanup"]="PASS"
            except (ValueError,OSError,subprocess.SubprocessError):
                result["cleanup"]="FAIL"
                result["status"]="INCOMPLETE"
        result["elapsed_seconds"]=round(time.monotonic()-start,3)
        (out/"receipt.json").write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
        print(json.dumps(result,indent=2))
    return 0 if result["status"]=="DIAGNOSTIC_PASS" else 2


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",required=True)
    p.add_argument("--confirm-disposable",action="store_true")
    p.add_argument("--medium-seed-only",action="store_true")
    a=p.parse_args()
    if not a.confirm_disposable:
        raise SystemExit(2)
    raise SystemExit(run(a.out,a.medium_seed_only))
