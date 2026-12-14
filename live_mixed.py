"""Repeated actual-stack distinct-row 80/20 diagnostic; not a competitive result."""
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

POSTS=4000
ROUNDS=3
RATE=10
SECONDS=10
CAP=180
WRITES=20


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def latency_cohort(platform):
    require(platform in read_bench.MIXED_RESPONSE,"unsupported mixed platform")
    return ("FULL_RECORD_HTTP_ACK" if read_bench.MIXED_RESPONSE[platform]=="full_record"
            else "EMPTY_HTTP_ACK_WITH_UNTIMED_READBACK")


def inspect(folder,platform,manifest,rc,origin,*,gateway=False):
    path=folder/"receipt.json"
    group,rows=report.extract(path)
    raw=json.loads(path.read_text())
    require(not gateway or platform=="supabase","gateway requires Supabase")
    topology="official_envoy_gateway" if gateway else ("direct_rest" if platform=="supabase" else "native_api")
    require(group["platform"]==platform and group["mode"]=="mixed" and group["topology"]==topology and
            group["write_response_contract"]==read_bench.MIXED_RESPONSE[platform] and
            group["tenant"]==group["owner"]==0 and group["rate"]==RATE and group["seconds"]==SECONDS and
            group["write_percent"]==20 and group["slo_ms"]==50 and raw["fixture"]==manifest and
            raw["repeat"]==1 and len(rows)==len(raw["trials"])==1,"mixed receipt identity mismatch")
    trial=raw["trials"][0]
    plan=folder/"plan.json"
    plan_bytes=plan.read_bytes()
    require(hashlib.sha256(plan_bytes).hexdigest()==raw["plan_sha256"],"mixed plan digest mismatch")
    planned=json.loads(plan_bytes)
    # Reconstruct the plan from the verified fixture, not the trial's claimed row set.
    expected=read_bench.extend_plan(read_bench.plan(platform,origin,manifest,0,RATE,SECONDS),"mixed",20,0)
    if gateway:
        read_bench.gateway_mixed_plan(expected,manifest)
    elif platform=="supabase":
        read_bench.direct_rest_plan(expected,allow_ci_mixed=True)
    require(planned==expected and len(expected["writes"])==WRITES,"mixed planned rows mismatch")
    summary_bytes=(folder/"trial-1.json").read_bytes()
    summary=json.loads(summary_bytes)
    read_bench.validate_failures(summary,required=True)
    measured=read_bench.validate_mode(summary,read_bench.validate_summary(summary,RATE,SECONDS),"mixed",expected)
    require(all(measured[k]==trial.get(k) for k in ("counts","latency_ms","mutation_counts","mutation_verified","failure_counts")),
            "mixed raw summary mismatch")
    require(rc==0 and rows[0]["status"]=="DIAGNOSTIC_PASS" and measured["mutation_verified"] and
            measured["mutation_counts"]["write_attempts"]==WRITES and not measured["counts"]["invalid"] and
            not measured["counts"]["dropped"],"mixed trial failed")
    return dict(**({"aligned_resources":trial["aligned_resources"]} if "aligned_resources" in trial else {}),
                counts=measured["counts"],mutation_counts=measured["mutation_counts"],
                latency_ms=measured["latency_ms"],failure_counts=measured["failure_counts"],
                measured_reads=measured["counts"]["valid"]-WRITES,measured_updates=WRITES,
                receipt_sha256=rows[0]["receipt_sha256"],summary_sha256=hashlib.sha256(summary_bytes).hexdigest(),
                plan_sha256=raw["plan_sha256"])


def run(platform,origin,fixture,manifest,token,out,evidence,scan_posts,*,anon_key=None,gateway=False):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    require(platform in read_bench.MIXED_RESPONSE and auth_probe.valid_token(token),"ordinary eligible platform required")
    read_bench.target_origin(origin)
    require(not gateway or (platform=="supabase" and origin=="http://127.0.0.1:18080"),"explicit full gateway required")
    require(manifest["profile"]=="small" and manifest["post_count"]==POSTS and manifest["seed"]==42,"mixed CI fixture mismatch")
    env={"BENCH_USER_TOKEN":token}
    if platform=="supabase":
        require(auth_probe.valid_token(anon_key) and anon_key!=token,"anonymous key required")
        env["BENCH_SUPABASE_ANON_KEY"]=anon_key
    out=Path(out)
    out.mkdir(mode=0o700,exist_ok=False)
    deadline=time.monotonic()+CAP
    evidence.update(kind="REPEATED_ACTUAL_STACK_TIMED_MIXED",platform=platform,status="INCOMPLETE",ranked_ready=False,
                    topology="official_envoy_gateway" if gateway else ("direct_rest" if platform=="supabase" else "native_api"),
                    latency_cohort=latency_cohort(platform),latency_cross_cohort_comparable=False,
                    persistence_and_restore_timed=False,
                    response_contract=read_bench.MIXED_RESPONSE[platform],fixture=manifest,
                    rate=RATE,seconds_per_trial=SECONDS,write_percent=20,cap_seconds=CAP,
                    completed_rounds=0,measured_reads=0,measured_updates=0,
                    rounds=[{"round":i+1,"status":"NOT_RUN"} for i in range(ROUNDS)])
    def verify():
        n=scan_posts()
        require(type(n) is int and n==POSTS,"independent full post scan failed")
        return n
    def save():
        evidence["elapsed_seconds"]=CAP-(deadline-time.monotonic())
        (out/"mixed.json").write_text(json.dumps(evidence,indent=2,allow_nan=False)+"\n")
    profiles=dataset.load_profiles()
    profiles=dict(profiles,dataset_rows=dict(profiles["dataset_rows"],small=POSTS))
    try:
        with patch.object(dataset,"load_profiles",return_value=profiles),patch.dict(os.environ,env):
            require(dataset.verify(fixture)==manifest,"mixed fixture identity mismatch")
            evidence["independently_verified_before"]=verify()
            for cycle in evidence["rounds"]:
                require(deadline-time.monotonic()>=75,"insufficient mixed trial budget")
                cycle["status"]="INCOMPLETE"
                folder=out/str(cycle["round"])
                try:
                    rc=read_bench.run(platform,origin,fixture,0,RATE,SECONDS,1,True,mode="mixed",
                                      write_percent=20,owner=0,output=folder,direct_rest=platform=="supabase" and not gateway,
                                      ci_direct_mixed=platform=="supabase" and not gateway,
                                      **({"ci_gateway_mixed":True} if gateway else {}))
                    cycle["exit_code"]=rc
                    cycle["measurement"]=inspect(folder,platform,manifest,rc,origin,**({"gateway":True} if gateway else {}))
                finally:
                    # A failed or timed-out request may have committed. Never
                    # start another round until independent exact state is proved.
                    if (folder/"receipt.json").is_file():
                        cycle["receipt_sha256"]=hashlib.sha256((folder/"receipt.json").read_bytes()).hexdigest()
                    cycle["independently_verified_after"]=verify()
                require(time.monotonic()<=deadline,"mixed accounting deadline exceeded")
                cycle["status"]="PASS"
                evidence["completed_rounds"]+=1
                for key in ("measured_reads","measured_updates"):
                    evidence[key]+=cycle["measurement"][key]
                save()
            require(evidence["completed_rounds"]==ROUNDS and evidence["measured_updates"]==ROUNDS*WRITES,
                    "incomplete mixed campaign")
            evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        if time.monotonic()>deadline:
            evidence["status"]="INCOMPLETE"
        save()
    require(evidence["status"]=="DIAGNOSTIC_PASS","mixed campaign incomplete")
    return evidence
