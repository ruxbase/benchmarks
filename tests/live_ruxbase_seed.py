"""Short live-stack diagnostic on a fresh receipt-bound Docker deployment only."""
import argparse
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dataset
import seed_ruxbase as seed
import auth_load


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--deployment",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    seed.require(a.confirm_disposable,"disposable confirmation required")
    port=seed.deployment_origin(a.deployment)
    client=seed.Client(port,180)
    email=os.environ["BENCH_ADMIN_EMAIL"]
    password=os.environ["BENCH_ADMIN_PASSWORD"]
    admin=seed.auth(client,"_superusers",email,password)
    # Only the isolated CI stack: enable batch for setup, not timed requests.
    seed.ok(client,"PATCH","/api/settings",admin,{"batch":{"enabled":True,"maxRequests":25,"timeout":30,"maxBodySize":2097152}})
    out=Path(a.out)
    out.mkdir(mode=0o700,exist_ok=False)
    # CI-only 200-post dataset. Do not change the public benchmark profiles.
    with patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":200}}):
        dataset.generate(out/"fixture","small",42)
        manifest=dataset.verify(out/"fixture")
        result=seed.seed(client,manifest,email,password,out/"seed")
    seed.require(result["status"]=="DIAGNOSTIC_PASS" and sum(result["verified_rows"].values())==1100,"live seed validation failed")
    auth={}
    try:
        auth_load.run("ruxbase",f"http://127.0.0.1:{port}",manifest,
                      json.loads((out/"seed/users.local.json").read_text()),auth)
    finally:
        print(json.dumps({"auth_concurrency":auth},indent=2,allow_nan=False))
    import live_timed
    timed={}
    entry=json.loads((out/"seed/users.local.json").read_text())[dataset.record_id("u",0)]
    token=seed.auth(seed.Client(port,20),"bench_users",entry["email"],entry["password"],dataset.record_id("u",0))
    try:
        live_timed.run("ruxbase",f"http://127.0.0.1:{port}",out/"fixture",manifest,token,out/"timed",timed)
    finally:
        print(json.dumps({"timed":timed},indent=2,allow_nan=False))
    print(json.dumps({"status":"LIVE_RUXBASE_DIAGNOSTIC_PASS","rows":1100,"verified_rows":result["verified_rows"],"probes":result["probes"],"ranked_ready":False},indent=2))
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (seed.SeedError,OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
        print(f"Live Ruxbase diagnostic failed: {exc if isinstance(exc,seed.SeedError) else type(exc).__name__}",file=sys.stderr)
        raise SystemExit(2)
