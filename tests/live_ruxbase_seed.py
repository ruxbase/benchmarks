"""Short live-stack diagnostic on a fresh receipt-bound Docker deployment only."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dataset
import seed_ruxbase as seed
import auth_load
import live_mixed


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--deployment",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--confirm-disposable",action="store_true")
    p.add_argument("--medium-seed-only",action="store_true")
    p.add_argument("--source-lock",help="selected source lock; default is the canonical lock")
    p.add_argument("--auth-associations",action="store_true",help="opt-in persisted auth association check")
    p.add_argument("--medium-setup-seconds",type=int,default=None,help="bounded medium setup budget (2700..10800); extended only for authorized local diagnostics")
    a=p.parse_args()
    seed.require(a.confirm_disposable,"disposable confirmation required")
    port=seed.deployment_origin(a.deployment,a.source_lock)
    project=None
    import build_provenance as b
    hosted=b.is_hosted()
    seed.require(a.medium_setup_seconds is None or a.medium_seed_only,"medium setup budget applies to medium seed only")
    budget=seed.medium_setup_budget(a.medium_setup_seconds,hosted) if a.medium_seed_only else seed.MEDIUM_SETUP_SECONDS
    if a.medium_seed_only:
        import live_fixture_scan,platform_envelope
        project=json.loads((Path(a.deployment)/'compose.json').read_text())['name']
        live_fixture_scan.guard_medium(platform_envelope.enabled(),project=project)
    client=seed.Client(port,budget if a.medium_seed_only else 300)
    email=os.environ["BENCH_ADMIN_EMAIL"]
    password=os.environ["BENCH_ADMIN_PASSWORD"]
    admin=seed.auth(client,"_superusers",email,password)
    # Only the isolated CI stack: enable batch for setup, not timed requests.
    seed.ok(client,"PATCH","/api/settings",admin,{"batch":{"enabled":True,"maxRequests":25,"timeout":30,"maxBodySize":2097152}})
    out=Path(a.out)
    out.mkdir(mode=0o700,exist_ok=False)
    local_before=b.local_observation(a.deployment,a.source_lock) if a.medium_seed_only and not hosted else None
    # Shared CI-only 4000-post dataset for distinct ordinary mixed updates.
    with (nullcontext() if a.medium_seed_only else patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":live_mixed.POSTS}})):
        dataset.generate(out/"fixture","medium" if a.medium_seed_only else "small",42)
        manifest=dataset.verify(out/"fixture")
        result=seed.seed(client,manifest,email,password,out/"seed",medium_seed_only=a.medium_seed_only,project=project if a.medium_seed_only else None,auth_check=a.auth_associations,setup_budget_seconds=budget)
    seed.require(result["status"]=="DIAGNOSTIC_PASS" and sum(result["verified_rows"].values())==manifest["total_rows"],"live seed validation failed")
    if a.medium_seed_only:
        deployment=Path(a.deployment)
        if hosted:
            before=json.loads((deployment/"running-build-before.json").read_text())
            cid=b.cmd(["docker","compose","--env-file",".env","-f","compose.json","ps","-q","app"],cwd=deployment)
            image=b.cmd(["docker","inspect","--format","{{.Image}}",cid])
            after=b.running(deployment,{"inventory":{"services":{"app":{"container_id":cid,"image_id":image}}}})
            result["runtime_generation_basis"]="HOSTED_BUILD_PROVENANCE"
        else:
            after=b.local_observation(deployment,a.source_lock)
            before=local_before
            result["runtime_generation_basis"]="AUTHORIZED_LOCAL_PRE_POST_SEED"
        b.check_generation(before,after)
        result["runtime_generation_verified"]=True
        (out/"seed/receipt.json").write_text(json.dumps(result,indent=2)+"\n")
        print(json.dumps(result,indent=2))
        return 0
    import platform_envelope
    if platform_envelope.enabled():
        import aligned_native
        aligned_native.bind(json.loads((Path(a.deployment)/"resource-before.json").read_text()),out/"workflow-resources")
    auth={}
    try:
        auth_load.run("ruxbase",f"http://127.0.0.1:{port}",manifest,
                      json.loads((out/"seed/users.local.json").read_text()),auth)
    finally:
        (out/"auth.json").write_text(json.dumps(auth,indent=2,allow_nan=False)+"\n")
        print(json.dumps({"auth_concurrency":auth},indent=2,allow_nan=False))
    import live_timed
    timed={}
    entry=json.loads((out/"seed/users.local.json").read_text())[dataset.record_id("u",0)]
    token=seed.auth(seed.Client(port,20),"bench_users",entry["email"],entry["password"],dataset.record_id("u",0))
    try:
        live_timed.run("ruxbase",f"http://127.0.0.1:{port}",out/"fixture",manifest,token,out/"timed",timed)
    finally:
        print(json.dumps({"timed":timed},indent=2,allow_nan=False))
    mixed={}
    try:
        live_mixed.run("ruxbase",f"http://127.0.0.1:{port}",out/"fixture",manifest,token,out/"mixed",mixed,
                       lambda:seed.verify_table(seed.Client(port,40),"posts",manifest,admin))
    finally:
        print(json.dumps({"timed_mixed":mixed},indent=2,allow_nan=False))
    print(json.dumps({"status":"LIVE_RUXBASE_DIAGNOSTIC_PASS","rows":manifest["total_rows"],"verified_rows":result["verified_rows"],"probes":result["probes"],"ranked_ready":False},indent=2))
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (seed.SeedError,OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
        print(f"Live Ruxbase diagnostic failed: {exc if isinstance(exc,seed.SeedError) else type(exc).__name__}",file=sys.stderr)
        raise SystemExit(2)
