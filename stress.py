#!/usr/bin/env python3
"""Bounded point-read arrival-rate ladder; no sustainable throughput claim."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

import campaign
import dataset
import read_bench
import report

RATES=(10,100,500)
SECONDS=10
STAGE_CAP=50
CAP=180
P95_MS=20


def require(ok,message):
    if not ok:
        raise ValueError(message)


def inspect(path,platform,manifest,tenant,rate,child_state,exit_code,topology="native_api"):
    group,rows=report.extract(path)
    raw=json.loads(path.read_text())
    require(group["platform"]==platform and group["mode"]=="read" and group["rate"]==rate and
            group["seconds"]==SECONDS and group["tenant"]==tenant and group["slo_ms"]==P95_MS and group["topology"]==topology and
            raw["fixture"]==manifest and raw["repeat"]==1 and len(rows)==1 and len(raw["trials"])==1,
            "mismatched step receipt")
    row=rows[0]
    trial=raw["trials"][0]
    # The Python CLI exits 1 for a failed diagnostic; k6 itself can exit
    # with a different nonzero threshold code (e.g. 99). Do not equate them.
    require((child_state,exit_code,raw["status"]) in
            (("COMPLETED",0,"DIAGNOSTIC_PASS"),("FAIL",1,"FAIL")),"child status mismatch")
    plan=path.parent/"plan.json"
    summary=path.parent/"trial-1.json"
    require(plan.is_file() and summary.is_file() and
            hashlib.sha256(plan.read_bytes()).hexdigest()==raw["plan_sha256"],"missing raw evidence")
    if topology=="official_envoy_gateway":
        expected=read_bench.gateway_read_plan(read_bench.extend_plan(read_bench.plan(platform,"http://127.0.0.1:18080",manifest,tenant,rate,SECONDS),"read"),manifest)
        require(json.loads(plan.read_text())==expected,"gateway ladder plan mismatch")
    check=read_bench.validate_summary(json.loads(summary.read_text()),rate,SECONDS)
    require(check.get("arrival_scheduler")==trial.get("arrival_scheduler"),"raw scheduler mismatch")
    require(check["counts"]==trial["counts"] and check["latency_ms"]==trial["latency_ms"] and
            check.get("failure_counts")==trial.get("failure_counts"),"raw summary mismatch")
    require(row["status"] in ("DIAGNOSTIC_PASS","FAIL"),"incomplete step")
    evidence={k:row[k] for k in ("valid","invalid","dropped","goodput_ops_s","slo_goodput_ops_s","p50_ms","p95_ms","p99_ms","error_fraction")}
    if "aligned_resources" in trial:
        evidence["aligned_resources"]=trial["aligned_resources"]
    evidence["failure_counts"]=check.get("failure_counts")  # None for historical unclassified evidence.
    evidence["receipt_sha256"]=row["receipt_sha256"]
    evidence["summary_sha256"]=hashlib.sha256(summary.read_bytes()).hexdigest()
    if row["invalid"]:
        # More precise evidence, identical fail-closed disposition for every invalid response.
        failures=check.get("failure_counts")
        if failures is None:
            state="SEMANTIC_OR_HTTP_FAILURE"
        elif failures["semantic_mismatch"]:
            state="SEMANTIC_FAILURE"
        else:
            state="HTTP_OR_TRANSPORT_FAILURE"
    elif row["dropped"]:
        require(row["status"]=="FAIL" and child_state=="FAIL","false pass with dropped iterations")
        state="DROPPED_OFFERS"
    else:
        require(row["status"]=="DIAGNOSTIC_PASS" and child_state=="COMPLETED" and exit_code==0,"unsuccessful step")
        state="SLO_NOT_MET" if row["p95_ms"]>P95_MS else "STEP_PASS"
    return state,evidence


def failure_evidence(folder,exc):
    # Only hashes, fixed stage/status codes and bounded numeric counts.
    evidence={"inspection_failure_class":type(exc).__name__}
    for filename,key in (("receipt.json","receipt"),("plan.json","plan"),("trial-1.json","summary")):
        path=folder/filename
        try:
            if not path.is_file() or path.stat().st_size>4*1024*1024:
                evidence[key+"_available"]=False
                continue
            raw=path.read_bytes()
            evidence[key+"_available"]=True
            evidence[key+"_sha256"]=hashlib.sha256(raw).hexdigest()
            if key=="receipt":
                data=json.loads(raw)
                trials=data.get("trials",[])
                if isinstance(trials,list) and len(trials)==1 and isinstance(trials[0],dict):
                    t=trials[0]
                    for name,allowed in (("status",("DIAGNOSTIC_PASS","FAIL","TIMEOUT","INVALID_EVIDENCE")),
                                         ("failure_stage",("K6_EXECUTION","SUMMARY_PARSE","SCENARIO_TIMESTAMP",
                                            "FAILURE_ACCOUNTING","SUMMARY_VALIDATION","SUMMARY_MISSING")),
                                         ("failure_class",("ValueError","OSError","TypeError","KeyError",
                                            "JSONDecodeError","TimeoutExpired","FileNotFoundError"))):
                        if t.get(name) in allowed:
                            evidence["trial_"+name]=t[name]
                    if type(t.get("exit_code")) is int and -255<=t["exit_code"]<=255:
                        evidence["k6_exit_code"]=t["exit_code"]
            if key=="summary":
                data=json.loads(raw)
                counts={}
                for name in ("valid","invalid","dropped","within_slo","iterations"):
                    if type(data.get(name)) is int and 0<=data[name]<=10000000:
                        counts[name]=data[name]
                evidence["unvalidated_summary_counts"]=counts
        except (OSError,ValueError,TypeError,AttributeError):
            evidence[key+"_parse_status"]="UNAVAILABLE"
    return evidence


def run(platform,origin,fixture,out,tenant=0,confirmed=False,*,stage_runner=None,topology="native_api"):
    require(topology in ("native_api","direct_rest","official_envoy_gateway") and
            (topology=="native_api" or (platform=="supabase" and stage_runner is not None)),
            "invalid ladder topology")
    if topology=="official_envoy_gateway":
        require(origin=="http://127.0.0.1:18080" and tenant==0,"invalid hosted gateway origin")
    require(confirmed and platform in read_bench.RANKED and type(tenant) is int and 0<=tenant<100,"disposable confirmation required")
    read_bench.target_origin(origin)
    fixture=Path(fixture).resolve(strict=True)
    manifest=dataset.verify(fixture)
    out=Path(out).resolve()
    out.mkdir(mode=0o700,exist_ok=False)
    start=time.monotonic()
    deadline=start+CAP
    result={"kind":"BOUNDED_READ_LADDER","ranked_ready":False,"status":"INCOMPLETE",
            "platform":platform,"tenant":tenant,"fixture":manifest,"cap_seconds":CAP,"topology":topology,
            "p95_slo_ms":P95_MS,"steps":[{"rate":r,"seconds":SECONDS,"state":"NOT_RUN"} for r in RATES],
            "highest_passing_tested_rate":None,"saturation_rate":None}
    def save():
        result["elapsed_seconds"]=time.monotonic()-start
        tmp=out/"ladder.tmp"
        tmp.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
        tmp.replace(out/"ladder.json")
    save()
    try:
        for step in result["steps"]:
            if deadline-time.monotonic()<STAGE_CAP:
                step["state"]="TIME_BUDGET_EXHAUSTED"
                break
            rate=step["rate"]
            folder=out/str(rate)
            args=[sys.executable,str(campaign.ROOT/"read_bench.py"),"--platform",platform,"--origin",origin,
                  "--dataset",str(fixture),"--tenant",str(tenant),"--mode","read","--rate",str(rate),
                  "--seconds",str(SECONDS),"--repeat","1","--out",str(folder),"--confirm-disposable"]
            step["state"]="RUNNING"
            save()
            try:
                stage_deadline=min(deadline,time.monotonic()+STAGE_CAP)
                if stage_runner is None:
                    child_state,exit_code=campaign.child(args,stage_deadline,out/(str(rate)+".stdout"))
                else:
                    child_state,exit_code=stage_runner(rate,folder,stage_deadline)
                if time.monotonic()>stage_deadline:
                    child_state,exit_code="TIMEOUT",None
                step["child_state"]=child_state
                step["exit_code"]=exit_code
                if child_state=="TIMEOUT":
                    step["state"]="TIMEOUT"
                    break
                path=folder/"receipt.json"
                step["state"],step["measurement"]=inspect(path,platform,manifest,tenant,rate,child_state,exit_code,topology)
                step["receipt"]=str(path.relative_to(out))
            except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as exc:
                step["state"]="INVALID_EVIDENCE"
                step["failure_evidence"]=failure_evidence(folder,exc)
                break
            finally:
                save()
            if step["state"]=="STEP_PASS":
                result["highest_passing_tested_rate"]=rate
            else:
                break
        states=[x["state"] for x in result["steps"]]
        if all(x=="STEP_PASS" for x in states):
            result["status"]="DIAGNOSTIC_PASS"
            result["boundary"]="NOT_REACHED"
        elif any(x in ("DROPPED_OFFERS","SLO_NOT_MET") for x in states):
            result["status"]="LIMIT_OBSERVED"
            result["boundary"]="FIRST_TESTED_LIMIT_NOT_SUSTAINABLE_RATE"
        if time.monotonic()>deadline:
            result["status"]="INCOMPLETE"
            result["boundary"]="DEADLINE_EXCEEDED"
    finally:
        save()
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--platform",choices=read_bench.RANKED,required=True)
    p.add_argument("--origin",required=True)
    p.add_argument("--dataset",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--tenant",type=int,default=0)
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    try:
        result=run(a.platform,a.origin,a.dataset,a.out,a.tenant,a.confirm_disposable)
        print(json.dumps(result,indent=2,allow_nan=False))
        return 0 if result["status"] in ("DIAGNOSTIC_PASS","LIMIT_OBSERVED") else 1
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
        print("Read ladder failed; inspect partial sanitized evidence.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
