"""Actual stack smoke load using the common k6 engine, not a performance rank."""
import hashlib
import json
import os
from pathlib import Path
import time
from unittest.mock import patch

import auth_probe
import dataset
import read_bench
import report
import stress

CAP=120
RATE=10
SECONDS=10


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def availability_failure_candidate(ladder):
    """Recognize a measured failed stage, never a passing rate or saturation result."""
    if ladder.get("status")!="INCOMPLETE" or ladder.get("ranked_ready") is not False:
        return False
    steps=ladder.get("steps",[])
    if [s.get("rate") for s in steps]!=list(stress.RATES):
        return False
    if any(s.get("seconds")!=stress.SECONDS for s in steps):
        return False
    failed=[i for i,s in enumerate(steps) if s.get("state")=="HTTP_OR_TRANSPORT_FAILURE"]
    if len(failed)!=1 or failed[0]==0:
        return False
    i=failed[0]
    if any(s.get("state")!="STEP_PASS" for s in steps[:i]) or any(
            s.get("state")!="NOT_RUN" for s in steps[i+1:]):
        return False
    if ladder.get("highest_passing_tested_rate")!=steps[i-1]["rate"] or ladder.get("saturation_rate") is not None:
        return False
    step=steps[i]
    if step.get("child_state")!="FAIL" or step.get("exit_code")!=1:
        return False
    m=step.get("measurement",{})
    invalid=m.get("invalid")
    valid=m.get("valid")
    if type(invalid) is not int or invalid<=0 or type(valid) is not int or valid<=0:
        return False
    try:
        counts=read_bench.validate_failures(m,required=True)
    except (ValueError,TypeError,KeyError):
        return False
    return counts["transport_timeout"]+counts["http_5xx"]==invalid


def verify_after_availability_failure(ladder,stage,folder,platform,manifest,topology,deadline,evidence):
    """Hosted CI evidence gate only; preserve the original strict failed ladder."""
    evidence.update(status="INCOMPLETE",ranked_ready=False,rate=stress.RATES[0],
                    seconds=stress.SECONDS,original_ladder_status=ladder.get("status"))
    require(availability_failure_candidate(ladder),"unclassified or non-availability ladder failure")
    stage_deadline=min(deadline,time.monotonic()+stress.STAGE_CAP)
    require(stage_deadline-time.monotonic()>=45,"insufficient post-limit verification budget")
    state,code=stage(stress.RATES[0],folder,stage_deadline)
    require(time.monotonic()<=stage_deadline,"post-limit verification deadline exceeded")
    result,measurement=stress.inspect(folder/"receipt.json",platform,manifest,0,stress.RATES[0],
                                      state,code,topology)
    evidence.update(step_state=result,child_state=state,exit_code=code,measurement=measurement)
    counts=measurement.get("failure_counts")
    require(result=="STEP_PASS" and counts is not None and not any(counts.values()),
            "post-limit read or isolation verification failed")
    evidence["status"]="OBSERVED_AVAILABILITY_FAILURE"


def run(platform,origin,fixture,manifest,token,out,evidence,*,anon_key=None,appwrite_project=None,direct_rest=False):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    require(platform in read_bench.RANKED and auth_probe.valid_token(token),"ordinary token required")
    read_bench.target_origin(origin)
    require(manifest["profile"]=="small" and manifest["post_count"] in (200,4000,10000),"unexpected CI fixture")
    require(not direct_rest or platform=="supabase","invalid direct REST mode")
    env={"BENCH_USER_TOKEN":token}
    if platform=="supabase":
        require(auth_probe.valid_token(anon_key) and anon_key!=token,"anonymous key required")
        env["BENCH_SUPABASE_ANON_KEY"]=anon_key
    if platform=="appwrite":
        require(appwrite_project=="rbbench-appwrite-ci","disposable Appwrite project required")
        env["BENCH_APPWRITE_PROJECT"]=appwrite_project
    fixture=Path(fixture)
    out=Path(out)
    out.mkdir(mode=0o700,exist_ok=False)
    evidence.update(kind="ACTUAL_STACK_K6_SMOKE",platform=platform,status="INCOMPLETE",ranked_ready=False,
                    cap_seconds=CAP,rate=RATE,seconds_per_trial=SECONDS,fixture_posts=manifest["post_count"],
                    topology="direct_rest" if direct_rest else "native_api",
                    trials=[{"mode":m,"status":"NOT_RUN"} for m in ("read","query")])
    start=time.monotonic()
    try:
        # Verify the explicitly CI-only tiny fixture without changing the
        # public dataset profiles or enabling it for operator measurements.
        profiles=dataset.load_profiles()
        profiles=dict(profiles,dataset_rows=dict(profiles["dataset_rows"],small=manifest["post_count"]))
        with patch.object(dataset,"load_profiles",return_value=profiles),patch.dict(os.environ,env):
            require(dataset.verify(fixture)==manifest,"fixture identity mismatch")
            for trial in evidence["trials"]:
                require(CAP-(time.monotonic()-start)>=45,"insufficient remaining budget")
                mode=trial["mode"]
                trial["status"]="INCOMPLETE"
                folder=out/mode
                rc=read_bench.run(platform,origin,fixture,0,RATE,SECONDS,1,True,mode=mode,output=folder,direct_rest=direct_rest)
                path=folder/"receipt.json"
                group,rows=report.extract(path)
                raw=json.loads(path.read_text())
                require(group["platform"]==platform and group["mode"]==mode and group["tenant"]==0 and
                        group["rate"]==RATE and group["seconds"]==SECONDS and group["topology"]==evidence["topology"] and
                        raw["fixture"]==manifest and raw["repeat"]==1 and len(rows)==1,"trial identity mismatch")
                row=rows[0]
                trial.update(status=row["status"],receipt_sha256=row["receipt_sha256"],exit_code=rc)
                if "valid" in row:
                    summary=folder/"trial-1.json"
                    plan=folder/"plan.json"
                    require(hashlib.sha256(plan.read_bytes()).hexdigest()==raw["plan_sha256"],"plan digest mismatch")
                    summary_bytes=summary.read_bytes()
                    measured=read_bench.validate_summary(json.loads(summary_bytes),RATE,SECONDS)
                    require(measured["counts"]==raw["trials"][0]["counts"] and
                            measured["latency_ms"]==raw["trials"][0]["latency_ms"] and
                            measured.get("failure_counts")==raw["trials"][0].get("failure_counts"),"raw trial mismatch")
                    trial["summary_sha256"]=hashlib.sha256(summary_bytes).hexdigest()
                    trial["measurement"]={k:row[k] for k in ("valid","invalid","dropped","goodput_ops_s","slo_goodput_ops_s","p50_ms","p95_ms","p99_ms","error_fraction")}
                    trial["measurement"]["failure_counts"]=measured.get("failure_counts")
                    if "aligned_resources" in raw["trials"][0]:
                        trial["aligned_resources"]=raw["trials"][0]["aligned_resources"]
                require(rc==0 and trial["status"]=="DIAGNOSTIC_PASS" and "measurement" in trial,
                        "actual stack timed trial did not pass")
                # Recheck the exact same plan and raw receipt; not a claim of
                # SLO success, resource admission or sustained throughput.
        require(time.monotonic()-start<=CAP,"actual stack smoke deadline exceeded")
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        evidence["elapsed_seconds"]=time.monotonic()-start
        (out/"live-timed.json").write_text(json.dumps(evidence,indent=2,allow_nan=False)+"\n")
    # Separate B07 budget; the read/query smoke receipt retains its own elapsed
    # time and status. No competitive rank, even if the ladder reaches 500.
    evidence["ladder"]={"status":"INCOMPLETE","ranked_ready":False}
    evidence["ladder_evidence_status"]="INCOMPLETE"
    ladder_deadline=time.monotonic()+stress.CAP
    try:
        with patch.object(dataset,"load_profiles",return_value=profiles),patch.dict(os.environ,env):
            def stage(rate,folder,deadline):
                # read_bench caps the k6 child at 45s for a 10s read trial.
                # Allow the same stage cap as stress.py and check elapsed
                # after returning; this path is not a hard process-group kill.
                require(deadline-time.monotonic()>=45,"insufficient stage budget")
                rc=read_bench.run(platform,origin,fixture,0,rate,stress.SECONDS,1,True,
                                  mode="read",output=folder,direct_rest=direct_rest)
                return ("COMPLETED" if rc==0 else "FAIL"),rc
            ladder=stress.run(platform,origin,fixture,out/"ladder",confirmed=True,stage_runner=stage,
                              topology=evidence["topology"])
            evidence["ladder"]=ladder
            if ladder["status"] in ("DIAGNOSTIC_PASS","LIMIT_OBSERVED"):
                evidence["ladder_evidence_status"]=ladder["status"]
            else:
                evidence["post_limit_verification"]={}
                verify_after_availability_failure(ladder,stage,out/"post-limit",platform,manifest,
                                                  evidence["topology"],ladder_deadline,
                                                  evidence["post_limit_verification"])
                evidence["ladder_evidence_status"]="OBSERVED_AVAILABILITY_FAILURE"
            require(time.monotonic()<=ladder_deadline,"actual ladder accounting deadline exceeded")
    finally:
        (out/"live-timed.json").write_text(json.dumps(evidence,indent=2,allow_nan=False)+"\n")
    return evidence
