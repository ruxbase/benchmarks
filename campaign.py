#!/usr/bin/env python3
"""Single-platform, bounded quick diagnostic campaign; not competitive admission."""
import argparse
import csv
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from bench import RANKED, ROOT
import read_bench
import report
import stage_resources

CAP = 300
SUPPORTED_MUTATION = ("ruxbase", "supabase")


def stages(platform, mutations, auth):
    if platform not in RANKED:
        raise ValueError("unknown platform")
    return [
        {"name":"read","budget_seconds":50,"state":"PLANNED"},
        {"name":"query","budget_seconds":50,"state":"PLANNED"},
        {"name":"mixed","budget_seconds":85,"state":"PLANNED" if mutations and platform in SUPPORTED_MUTATION else "UNSUPPORTED" if mutations else "NOT_REQUESTED"},
        {"name":"auth","budget_seconds":45,"state":"PLANNED" if auth and platform in SUPPORTED_MUTATION else "UNSUPPORTED" if auth else "NOT_REQUESTED"},
    ]


def child(args, deadline, output):
    remaining = deadline-time.monotonic()
    if remaining<=0:
        return "TIMEOUT", None
    env={k:v for k,v in os.environ.items() if k in (
        "PATH","HOME","SYSTEMROOT","TMPDIR","SSL_CERT_FILE","SSL_CERT_DIR","BENCH_USER_TOKEN",
        "BENCH_SUPABASE_ANON_KEY","BENCH_APPWRITE_PROJECT","BENCH_USER_EMAIL","BENCH_USER_PASSWORD")}
    # A separate process group allows timeout to stop both Python and k6.
    with output.open("xb") as f:
        p=subprocess.Popen(args,env=env,stdout=f,stderr=subprocess.DEVNULL,start_new_session=True)
        try:
            rc=p.wait(timeout=remaining)
            return ("COMPLETED" if rc==0 else "FAIL"),rc
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait(timeout=5)
            return "TIMEOUT",None


def run(platform,origin,fixture,out,tenant=0,owner=0,mutations=False,auth=False,confirmed=False,resource_project=None,resource_services=None):
    if not confirmed or not 0<=tenant<100 or owner not in (0,1):
        raise ValueError("disposable confirmation and canonical identity required")
    read_bench.target_origin(origin)
    if (resource_project is None)!=(resource_services is None):
        raise ValueError('resource project and service inventory must be supplied together')
    if resource_project is not None:
        stage_resources.validate_config(resource_project,resource_services,origin)
    fixture=Path(fixture).resolve(strict=True)
    out=Path(out).resolve()
    plan=stages(platform,mutations,auth)
    out.mkdir(mode=0o700,parents=False,exist_ok=False)
    start=time.monotonic()
    deadline=start+CAP
    result={"kind":"QUICK_DIAGNOSTIC_CAMPAIGN","platform":platform,"status":"INCOMPLETE",
            "ranked_ready":False,"cap_seconds":CAP,"stages":plan,
            "limitations":["one local pre-provisioned stack; setup excluded",
                           "no timed CRUD create/delete, realtime or storage",
                           "resource sampling is diagnostic; not complete runtime admission",
                           "no competitive ranking or runtime admission"]}
    result["resources_requested"]=resource_project is not None
    def save():
        result["elapsed_seconds"]=round(time.monotonic()-start,3)
        temp=out/"campaign.tmp"
        temp.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
        temp.replace(out/"campaign.json")
    save()
    receipts=[]
    failed=False
    try:
        for s in plan:
            if s["state"]!="PLANNED":
                continue
            if failed or time.monotonic()>=deadline:
                s["state"]="NOT_RUN"
                continue
            name=s["name"]
            args=[sys.executable,str(ROOT/("auth_probe.py" if name=="auth" else "read_bench.py")),
                  "--platform",platform,"--origin",origin,"--dataset",str(fixture),
                  "--tenant",str(tenant),"--owner",str(owner),"--confirm-disposable"]
            if name!="auth":
                args+=["--mode",name,"--rate","10","--seconds","10","--repeat","1","--out",str(out/name)]
            begin=time.monotonic()
            log=out/(name+".stdout")
            stage_deadline=min(deadline,begin+s["budget_seconds"])
            sampler=None
            try:
                if resource_project is not None and name!="auth":
                    sampler=stage_resources.Sampler(resource_project,resource_services,origin,out/(name+".resources.jsonl"),stage_deadline)
                    sampler.start()
                s["state"],s["exit_code"]=child(args,stage_deadline,log)
            except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
                s["state"]="INVALID_EVIDENCE"
            finally:
                if sampler is not None:
                    sampler.stop()
            if resource_project is not None:
                s["resource_status"]="NOT_MEASURED_AUTH_ONE_SHOT" if name=="auth" else "INCOMPLETE"
            s["elapsed_seconds"]=round(time.monotonic()-begin,3)
            if name!="auth":
                receipt=out/name/"receipt.json"
                if receipt.is_file():
                    receipts.append(receipt)
                    s["receipt"]=str(receipt.relative_to(out))
                if s["state"]=="COMPLETED":
                    if not receipt.is_file():
                        s["state"]="INVALID_EVIDENCE"
                    else:
                        try:
                            _,rows=report.extract(receipt)
                            if not rows or any(r["status"]!="DIAGNOSTIC_PASS" for r in rows):
                                s["state"]="INVALID_EVIDENCE"
                            if sampler is not None and s["state"]=="COMPLETED":
                                trial=json.loads(receipt.read_text())["trials"][0]
                                s["resources"]=sampler.summarize(trial["measurement_window"])
                                s["resource_status"]="DIAGNOSTIC_CAPTURED"
                        except (ValueError,OSError,KeyError,TypeError,AttributeError):
                            s["state"]="INVALID_EVIDENCE"
            elif s["state"]=="COMPLETED":
                try:
                    a=json.loads(log.read_text())
                    if a.get("kind")!="PASSWORD_LOGIN_DIAGNOSTIC" or a.get("status")!="DIAGNOSTIC_PASS" or a.get("platform")!=platform or a.get("ranked_ready") is not False:
                        s["state"]="INVALID_EVIDENCE"
                except (ValueError,OSError,TypeError,AttributeError):
                    s["state"]="INVALID_EVIDENCE"
            if s["state"]=="COMPLETED":
                s["state"]="DIAGNOSTIC_PASS"
            else:
                failed=True
            save()
        if receipts:
            try:
                combined=report.combine(receipts)
                (out/"report.json").write_text(json.dumps(combined,indent=2,allow_nan=False)+"\n")
                with (out/"trials.csv").open("x",newline="",encoding="utf-8") as f:
                    w=csv.DictWriter(f,fieldnames=report.COLUMNS)
                    w.writeheader()
                    w.writerows(combined["rows"])
            except (ValueError,OSError,KeyError,TypeError,AttributeError):
                result["report_error"]="INVALID_EVIDENCE"
                failed=True
        if any(s["state"] in ("PLANNED","NOT_RUN","FAIL","TIMEOUT","INVALID_EVIDENCE") for s in plan):
            failed=True
        result["status"]="FAIL" if failed else "PARTIAL" if any(s["state"]=="UNSUPPORTED" for s in plan) else "DIAGNOSTIC_PASS"
    finally:
        save()
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--platform",choices=RANKED,required=True)
    p.add_argument("--origin",required=True)
    p.add_argument("--dataset",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--tenant",type=int,default=0)
    p.add_argument("--owner",type=int,choices=(0,1),default=0)
    p.add_argument("--allow-mutations",action="store_true")
    p.add_argument("--include-auth",action="store_true")
    p.add_argument("--confirm-disposable",action="store_true")
    p.add_argument("--resource-project",help="disposable Compose project")
    p.add_argument("--resource-services",help="comma-separated full running service inventory")
    a=p.parse_args()
    try:
        r=run(a.platform,a.origin,a.dataset,a.out,a.tenant,a.owner,a.allow_mutations,a.include_auth,a.confirm_disposable,a.resource_project,a.resource_services.split(",") if a.resource_services else None)
        print(json.dumps(r,indent=2))
        return 0 if r["status"]=="DIAGNOSTIC_PASS" else 1
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
        print("Campaign failed; inspect partial evidence. No credentials emitted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
