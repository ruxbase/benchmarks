#!/usr/bin/env python3
"""One existing bounded private diagnostic, with separate raw SUT reconciliation."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import competitive_plan as plan
import competitive_runner as runner
import fixture_admission
import remote_resources as resources
import remote_transport as transport
import storage_witness
import vps_envelope as v

ROOT=Path(__file__).resolve().parent
HTTP=("read","query","mixed")
FEATURES=("auth","realtime","storage-lifecycle")
MUTATING=("mixed","realtime","storage-lifecycle")
BUDGET={"read":90,"query":90,"mixed":110,"auth":120,"realtime":100,"storage-lifecycle":120}
SCENARIO={"read":"B07","query":"B03","mixed":"B02","auth":"B04","realtime":"B05","storage-lifecycle":"B08"}


def need(ok,msg):
    if not ok: raise ValueError(msg)


def scope(a):
    need(a.platform in plan.PLATFORMS and a.mode in (*HTTP,*FEATURES)
         and isinstance(a.trial_id,str) and re.fullmatch(r"[a-f0-9]{32}",a.trial_id),
         "invalid trial scope")
    need(a.confirm_disposable is True and a.confirm_trusted_private_network is True,"explicit disposable private confirmation required")
    need((a.mode in MUTATING)==(a.allow_mutations is True),"mutation opt-in must match mode")
    need((a.platform,SCENARIO[a.mode]) not in plan.EXCLUSIONS,"non-equivalent workload excluded")
    transport.origin_for(a.peer,a.port)


def command(a,out):
    scope(a)
    http=a.mode in HTTP
    relative="workload/receipt.json" if http else "feature.json"
    argv=[sys.executable,str(ROOT/("remote_transport.py" if http else "remote_features.py"))]
    for name in ("platform","mode","local","peer","port","trial_id","sut","generator","target_receipt",
                 "probe_receipt","key_file","dataset"):
        argv.extend(("--"+name.replace("_","-"),str(getattr(a,name))))
    argv.extend(("--out",str(out/("workload" if http else relative)),
                 "--confirm-disposable","--confirm-trusted-private-network"))
    if a.mode in MUTATING: argv.append("--allow-mutations")
    if not http:
        need(bool(a.credentials),"private ordinary credential file required")
        argv.extend(("--credentials",str(a.credentials)))
    return argv,relative


def environment(a,supplied):
    names={"PATH","HOME","SYSTEMROOT","TMPDIR","SSL_CERT_FILE","SSL_CERT_DIR"}
    if a.mode in HTTP:
        names.add("BENCH_USER_TOKEN")
        if a.platform=="supabase": names.add("BENCH_SUPABASE_ANON_KEY")
        if a.platform=="appwrite": names.add("BENCH_APPWRITE_PROJECT")
    return {k:v for k,v in supplied.items() if k in names}


def validate_workload(j,row):
    mode=j["mode"]
    expected="API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED" if mode=="storage-lifecycle" else "DIAGNOSTIC_PASS"
    kind="PRIVATE_REMOTE_"+mode.upper()+"_DIAGNOSTIC" if mode in HTTP else "PRIVATE_REMOTE_FEATURE_DIAGNOSTIC"
    need(row["kind"]==kind and row["status"]==expected and row["ranked_ready"] is False
         and row["platform"]==j["platform"] and row["mode"]==mode and row["fixture"]==j["fixture"]
         and row["remote_transport"]==j["binding"],"workload receipt scope mismatch")
    if mode in HTTP:
        need((row["rate"],row["seconds"],row["repeat"])==(10,10,1) and len(row["trials"])==1
             and row["trials"][0]["private_route_rechecked"] is True,"remote diagnostic contract mismatch")
    else:
        need(row["private_route_rechecked"] is True,"post-route check missing")


def run(a,out,*,absolute_deadline=None):
    v.guard(a.confirm_disposable)
    out=Path(out).resolve()
    need(not out.is_relative_to(ROOT),"private output outside checkout required")
    argv,relative=command(a,out)
    out.mkdir(mode=0o700,parents=False,exist_ok=False)
    start=time.monotonic()
    need(absolute_deadline is None or (type(absolute_deadline) in (int,float) and math.isfinite(absolute_deadline)),
         "invalid inherited deadline")
    deadline=min(start+BUDGET[a.mode],absolute_deadline) if absolute_deadline is not None else start+BUDGET[a.mode]
    j={"kind":"CAMPAIGN_PRIVATE_TRIAL","status":"INCOMPLETE","ranked_ready":False,
       "competitive_admission":"HOLD","platform":a.platform,"mode":a.mode,"scenario":SCENARIO[a.mode],
       "trial_id":a.trial_id,"budget_seconds":BUDGET[a.mode],"actual_competitive_workloads":0,
       "resource_status":"NOT_RECONCILED","workload_file":relative,
       "fixture_reuse":"DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED" if a.mode in MUTATING else "REVIEW_REQUIRED"}
    try:
        runner.save(out,j)
        if time.monotonic()>=deadline:
            j["status"]="TIMEOUT"
            return j
        admission=transport.Admission(a)
        binding=admission.validate(admission.origin)
        j.update(binding=binding,fixture=fixture_admission.fixture(a.dataset),status="STARTED")
        runner.save(out,j)
        if time.monotonic()>=deadline:
            j["status"]="TIMEOUT"
            return j
        state,rc=runner.run_process(argv,deadline,out/"child.stdout",environment(a,os.environ))
        j["exit_code"]=rc
        receipt=out/relative
        if receipt.is_file() and not receipt.is_symlink():
            try:
                row,rh=resources.read(receipt)
                j["workload_sha256"]=rh
            except (ValueError,OSError,TypeError):
                row=None
        else:
            row=None
        j["status"]=state
        if state=="COMPLETED":
            need(rc==0 and row is not None,"missing workload receipt")
            validate_workload(j,row)
            need(admission.validate(admission.origin)==binding,"live admission changed")
            j["status"]="WORKLOAD_OBSERVED_REVIEW_REQUIRED"
        if time.monotonic()>=deadline: j["status"]="TIMEOUT"
    except (ValueError,OSError,KeyError,TypeError,AttributeError,subprocess.SubprocessError) as exc:
        j.update(status="TIMEOUT" if time.monotonic()>=deadline else "INVALID_EVIDENCE",failure_class=type(exc).__name__)
    finally:
        if j["status"]=="STARTED": j["status"]="INTERRUPTED"
        j["elapsed_seconds"]=round(time.monotonic()-start,6)
        runner.save(out,j)
    return j


def require_extras(mode,scan,witness):
    need((scan is not None)==(mode in MUTATING),"mutating trials require exact post-scan")
    need((witness is not None)==(mode=="storage-lifecycle"),"storage witness required only for lifecycle")


def reconcile(j,row,rh,capture,offset,bound,*,raw=None,plan_hash=None,scan=None,witness=None):
    need(j["kind"]=="CAMPAIGN_PRIVATE_TRIAL" and j["status"]=="WORKLOAD_OBSERVED_REVIEW_REQUIRED"
         and j["ranked_ready"] is False and j["competitive_admission"]=="HOLD" and j["exit_code"]==0
         and j["workload_sha256"]==rh and j["trial_id"]==j["binding"]["trial_id"]
         and 0<=j["elapsed_seconds"]<=BUDGET[j["mode"]],"incomplete or changed campaign trial")
    validate_workload(j,row)
    mode=j["mode"]
    require_extras(mode,scan,witness)
    if mode in HTTP:
        need(raw is not None and row.get("plan_sha256")==plan_hash and isinstance(plan_hash,str)
             and re.fullmatch(r"[a-f0-9]{64}",plan_hash),"raw summary and exact plan hash required")
        aligned=resources.reconcile(row,capture,offset,bound,raw)
    else:
        need(raw is None and plan_hash is None,"unexpected k6 artifacts")
        aligned=resources.reconcile_feature(row,capture,offset,bound)
    need(aligned["status"]=="REVIEW_REQUIRED" and aligned["ranked_ready"] is False
         and aligned["platform"]==j["platform"] and aligned["trial_id"]==j["trial_id"]
         and aligned["mode"]==mode,"resource reconciliation scope mismatch")
    result={"kind":"CAMPAIGN_TRIAL_RECONCILIATION","status":"CONTENT_MATCH_REVIEW_REQUIRED",
            "ranked_ready":False,"competitive_admission":"HOLD","platform":j["platform"],
            "mode":mode,"trial_id":j["trial_id"],"workload_sha256":rh,"resources":aligned,
            "independent_review":"REQUIRED","provenance":"OPERATOR_SUPPLIED_NOT_ATTESTED",
            "fixture_reuse":"NOT_AUTHORIZED","actual_competitive_workloads":0}
    if scan is not None:
        result["post_scan"]=fixture_admission.observe(j["platform"],scan,row["fixture"])
    if witness is not None:
        result["storage"]=storage_witness.reconcile(row,witness,offset,bound)
    return result


def hash_file(path):
    need(path.is_file() and not path.is_symlink(),"regular raw plan required")
    with path.open("rb") as f: raw=f.read(2*1024*1024+1)
    need(len(raw)<=2*1024*1024,"oversized plan")
    return hashlib.sha256(raw).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    a=sub.add_parser("run")
    for name in ("local","peer","sut","generator","target-receipt","probe-receipt","key-file","dataset","trial-id","out"):
        a.add_argument("--"+name,required=True)
    a.add_argument("--credentials")
    a.add_argument("--platform",choices=plan.PLATFORMS,required=True)
    a.add_argument("--mode",choices=(*HTTP,*FEATURES),required=True)
    a.add_argument("--port",type=int,required=True)
    for flag in ("confirm-disposable","confirm-trusted-private-network","allow-mutations"):
        a.add_argument("--"+flag,action="store_true")
    a.set_defaults(hosted=False)
    b=sub.add_parser("reconcile")
    for name in ("trial-dir","capture","out"): b.add_argument("--"+name,required=True)
    for name in ("post-scan","storage-witness"): b.add_argument("--"+name)
    b.add_argument("--clock-offset-ms",type=int,required=True)
    b.add_argument("--clock-uncertainty-ms",type=int,required=True)
    b.add_argument("--confirm-clock-bound",action="store_true")
    args=p.parse_args()
    try:
        if args.action=="run":
            result=run(args,args.out)
            return 0 if result["status"]=="WORKLOAD_OBSERVED_REVIEW_REQUIRED" else 2
        out=Path(args.out).resolve()
        need(args.confirm_clock_bound and not out.is_relative_to(ROOT),"explicit clock bound and private output required")
        root=Path(args.trial_dir).resolve()
        j,jh=resources.read(root/"campaign.json")
        relative="workload/receipt.json" if j["mode"] in HTTP else "feature.json"
        need(j["workload_file"]==relative,"unexpected receipt path")
        row,rh=resources.read(root/relative)
        capture,ch=resources.read(args.capture)
        raw,sh=resources.read(root/"workload/trial-1.json") if j["mode"] in HTTP else (None,None)
        ph=hash_file(root/"workload/plan.json") if j["mode"] in HTTP else None
        witness,wh=resources.read(args.storage_witness) if args.storage_witness else (None,None)
        result=reconcile(j,row,rh,capture,args.clock_offset_ms,args.clock_uncertainty_ms,
                         raw=raw,plan_hash=ph,scan=args.post_scan,witness=witness)
        result.update(journal_sha256=jh,capture_sha256=ch,summary_sha256=sh,plan_sha256=ph,witness_sha256=wh)
        v.private_write(out,json.dumps(result,indent=2,allow_nan=False)+"\n")
        return 0
    except (ValueError,OSError,KeyError,TypeError,AttributeError,ArithmeticError,subprocess.SubprocessError):
        print("Private campaign trial incomplete; no competitive admission granted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
