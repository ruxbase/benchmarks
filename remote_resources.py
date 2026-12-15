#!/usr/bin/env python3
"""Bounded SUT-side cgroup capture and offline remote window reconciliation."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import aligned_native as a
import fixture_admission
import host_admission as h
import read_bench
import resources as docker_resources
import vps_envelope as v

CAPTURE_SECONDS=60
FEATURE_CAPTURE_SECONDS=120
MAX_BYTES=2*1024*1024


def need(ok,msg):
    if not ok: raise ValueError(msg)


def read(path):
    with Path(path).open("rb") as f:
        raw=f.read(MAX_BYTES+1)
    need(len(raw)<=MAX_BYTES,"oversized evidence")
    return json.loads(raw),hashlib.sha256(raw).hexdigest()


def match_binding(remote,binding,trial_id):
    need(isinstance(trial_id,str) and re.fullmatch(r"[a-f0-9]{32}",trial_id)
         and remote.get("trial_id")==trial_id,"trial identity mismatch")
    for field in ("source_commit","source_tree","host_receipt_sha256","link_receipt_sha256"):
        need(remote[field]==binding[field],"host/link binding mismatch")


def align(samples,window,offset_ms,uncertainty_ms):
    # Offset = SUT clock minus generator clock. Select only intervals inside
    # the nominal arrival window for every possible offset in the bound.
    need(type(offset_ms) is int and abs(offset_ms)<=1000
         and type(uncertainty_ms) is int and 1<=uncertainty_ms<=100,"invalid declared clock bound")
    shifted=dict(window,start_unix_ms=window["start_unix_ms"]+offset_ms,
                 end_unix_ms=window["end_unix_ms"]+offset_ms)
    result=a.summarize(samples,shifted,margin_ms=uncertainty_ms)
    return dict(result,generator_window=window,clock_offset_ms=offset_ms,
                clock_uncertainty_ms=uncertainty_ms,clock_evidence="OPERATOR_DECLARED_NOT_ATTESTED")


def check_container_inventory(snapshot):
    expected=set() if snapshot["platform"]=="trailbase" else {
        row["container_id"] for row in snapshot["services"].values()}
    ids=docker_resources.docker(time.monotonic()+1,"ps","-aq","--no-trunc").splitlines()
    need(all(re.fullmatch(r"[a-f0-9]{64}",x) for x in ids)
         and len(ids)==len(set(ids)) and set(ids)==expected,"unexpected Docker inventory during capture")
    return len(ids)


class InventorySampler(a.Sampler):
    def __init__(self,receipt):
        super().__init__(receipt)
        self.inventory_checks=0

    def verify(self):
        super().verify()
        try:
            check_container_inventory(self.receipt)
        except subprocess.SubprocessError as exc:
            raise ValueError("Docker inventory unavailable") from exc
        self.inventory_checks+=1


def validate_sampled_inventory(capture):
    row=capture["sampled_inventory"]
    snapshot=capture["before"]["snapshot"]
    expected=0 if snapshot["platform"]=="trailbase" else snapshot["service_count"]
    need(row["scope"]=="LOCAL_DOCKER_INVENTORY_ONLY"
         and type(row["checks"]) is int and row["checks"]==len(capture["samples"])+1
         and type(row["expected_container_count"]) is int and row["expected_container_count"]==expected,
         "sampled inventory evidence incomplete")


def capture(args,evidence,*,bind=None,on_before=None):
    """`bind` and `on_before` default to the competitive behavior. `on_before`
    receives the genuine before observation once the SUT sampler is active."""
    v.guard(args.confirm_disposable)
    need(re.fullmatch(r"[a-f0-9]{32}",args.trial_id),"invalid trial id")
    args.phase="before"
    before=v.capture(args,bind=bind)
    duration=FEATURE_CAPTURE_SECONDS if getattr(args,"feature_window",False) else CAPTURE_SECONDS
    evidence.update(before=before,trial_id=args.trial_id,platform=args.platform,
                    capture_seconds=duration)
    sampler=InventorySampler(before["snapshot"])
    if duration==FEATURE_CAPTURE_SECONDS: sampler.sample_cap=160
    try:
        sampler.start()
        if on_before is not None: on_before(before)
        print("SUT sampler ready; run the single generator trial now.",flush=True)
        deadline=time.monotonic()+duration
        while time.monotonic()<deadline:
            need(sampler.error is None,"sampling failed")
            time.sleep(min(0.25,max(0,deadline-time.monotonic())))
    finally:
        sampler.stop()
        evidence.update(samples=sampler.samples,error_class=sampler.error,
                        sampled_inventory={"scope":"LOCAL_DOCKER_INVENTORY_ONLY","checks":sampler.inventory_checks,
                            "expected_container_count":0 if args.platform=="trailbase" else before["snapshot"]["service_count"]})
    need(sampler.error is None,"incomplete sampler")
    validate_sampled_inventory(evidence)
    args.phase="after"
    after=v.capture(args,bind=bind)
    evidence["after"]=after
    v.compare(before,after)
    evidence["status"]="CAPTURED_REVIEW_REQUIRED"


def validate_raw(workload,trial,raw):
    need(raw["arrival_scheduler"]==read_bench.ARRIVAL_SCHEDULER and
         type(raw["private_post_checks"]) is int and raw["private_post_checks"]==3
         and type(raw["scenario_start_ms"]) is int and raw["scenario_start_ms"]>0,
         "raw scheduler or authorization evidence missing")
    read_bench.validate_failures(raw,required=True)
    measured=read_bench.validate_mode(raw,read_bench.validate_summary(raw,10,10),
                                     workload["mode"],workload)
    need(all(trial.get(k)==v for k,v in measured.items()),"raw summary differs from trial")
    start=raw["scenario_start_ms"]
    need(trial["measurement_window"]=={"kind":"k6_nominal_arrival_window",
                                      "start_unix_ms":start,"end_unix_ms":start+10000},
         "raw scenario window mismatch")


def refuse_exploratory(capture):
    """Exploratory captures never enter competitive-style reconciliation."""
    session=((capture.get("before") or {}).get("session")) or {}
    need(capture.get("exploratory") is not True and session.get("exploratory") is not True,
         "exploratory capture is not competitive evidence")


def reconcile(workload,capture,offset_ms,uncertainty_ms,raw):
    refuse_exploratory(capture)
    need(capture["kind"]=="REMOTE_SUT_CAPTURE" and capture["status"]=="CAPTURED_REVIEW_REQUIRED"
         and capture["ranked_ready"] is False and capture["capture_seconds"]==CAPTURE_SECONDS
         and capture["error_class"] is None,"incomplete capture")
    need(workload["ranked_ready"] is False and workload["status"]=="DIAGNOSTIC_PASS"
         and workload["mode"] in ("read","query","mixed")
         and workload["kind"]=="PRIVATE_REMOTE_"+workload["mode"].upper()+"_DIAGNOSTIC"
         and (workload["rate"],workload["seconds"],workload["repeat"])==(10,10,1)
         and workload["arrival_scheduler"]==read_bench.ARRIVAL_SCHEDULER
         and workload["platform"]==capture["platform"] and len(workload["trials"])==1,
         "invalid remote workload")
    fixture_admission.scope(workload["fixture"])
    validate_sampled_inventory(capture)
    before,after=capture["before"],capture["after"]
    v.compare(before,after)
    need(before["platform"]==capture["platform"],"snapshot platform mismatch")
    match_binding(workload["remote_transport"],before["session"],capture["trial_id"])
    trial=workload["trials"][0]
    need(trial["trial"]==1 and trial["status"]=="DIAGNOSTIC_PASS" and trial["exit_code"]==0
         and trial["private_route_rechecked"] is True and trial["private_post_checks"]==3
         and trial["counts"]["valid"]==100 and trial["counts"]["invalid"]==trial["counts"]["dropped"]==0,
         "workload failed correctness gate")
    if workload["mode"]=="mixed":
        need(workload["platform"] in read_bench.MIXED_RESPONSE and workload["write_percent"]==20
             and workload["write_response_contract"]==read_bench.MIXED_RESPONSE[workload["platform"]]
             and trial["mutation_verified"] is True
             and trial["mutation_counts"]=={"write_attempts":20,"valid_writes":20,"persisted_writes":20,
                                             "restored_writes":20,"restore_failures":0},
             "invalid remote mutation evidence")
    validate_raw(workload,trial,raw)
    window=trial["measurement_window"]
    need(window["end_unix_ms"]-window["start_unix_ms"]==10000,"unexpected duration")
    samples=capture["samples"]
    need(45<=len(samples)<=70 and 55000<=samples[-1]["wall_ms"]-samples[0]["wall_ms"]<=65000
         and before["observed_unix"]*1000<=samples[0]["wall_ms"]
         and samples[-1]["wall_ms"]<(after["observed_unix"]+1)*1000,
         "capture window not bracketed")
    result=align(samples,window,offset_ms,uncertainty_ms)
    return dict(result,kind="REMOTE_SUT_ALIGNMENT",status="REVIEW_REQUIRED",
                platform=workload["platform"],trial_id=capture["trial_id"],
                mode=workload["mode"],plan_sha256=workload["plan_sha256"],
                service_count=before["snapshot"]["service_count"],profile=v.budget(),
                competitive_admission="NOT_ESTABLISHED",independent_review="REQUIRED")


def feature_capture_brackets(samples,window,offset_ms,uncertainty_ms):
    need(type(offset_ms) is int and abs(offset_ms)<=1000 and type(uncertainty_ms) is int
         and 1<=uncertainty_ms<=100,"invalid declared clock bound")
    need(samples[0]["wall_ms"]<=window["start_unix_ms"]+offset_ms-uncertainty_ms
         and samples[-1]["wall_ms"]>=window["end_unix_ms"]+offset_ms+uncertainty_ms,
         "feature capture does not fully bracket workflow")


def feature_window(workload,cap):
    window=workload["feature_window"]
    start,end=window["start_unix_ms"],window["end_unix_ms"]
    mono=workload["feature_monotonic_elapsed_ms"]
    need(window["kind"]=="remote_feature_workflow_window" and type(start) is int and type(end) is int
         and type(mono) is int and 3000<=end-start<=cap*1000 and 0<mono<=cap*1000
         and abs(end-start-mono)<=250,"invalid feature workflow timing")
    return window


def reconcile_feature(workload,capture,offset_ms,uncertainty_ms):
    refuse_exploratory(capture)
    need(workload["kind"]=="PRIVATE_REMOTE_FEATURE_DIAGNOSTIC" and workload["ranked_ready"] is False
         and workload["private_route_rechecked"] is True and workload["platform"]==capture["platform"],
         "invalid feature receipt")
    mode=workload["mode"]
    need(mode in ("auth","realtime","storage-download","storage-lifecycle"),"unsupported feature mode")
    need(workload["status"]==("API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED" if mode=="storage-lifecycle" else "DIAGNOSTIC_PASS"),
         "feature not complete")
    fixture_admission.scope(workload["fixture"])
    if mode=="auth":
        row=workload["auth"]
        need(row["status"]=="DIAGNOSTIC_PASS" and row["passed"]==8 and row["failed"]==row["not_run"]==0
             and len(row["attempts"])==8 and all(x["status"]=="DIAGNOSTIC_PASS" and x["cross_tenant_denied"] is True
             and x["anonymous_denied"] is True and bool(x["session_cleanup"]) for x in row["attempts"]),
             "auth evidence incomplete")
    elif mode=="realtime":
        row=workload["realtime"]
        need(row["status"]=="DIAGNOSTIC_PASS" and (row["acknowledged_mutations"],row["expected_pairs"],
             row["received_pairs"],row["restored_posts"],row["missing"],row["duplicates"],row["unexpected"])==(4,6,6,2,0,0,0),
             "Realtime evidence incomplete")
        if workload["platform"]=="supabase":
            need(row["restore_received_pairs"]==row["restore_expected_pairs"]==3 and row["closed_subscribers"]==4
                 and row["stream_failures"]==[],"WebSocket cleanup incomplete")
    else:
        import storage_repeat
        row=workload["storage"]
        need(row["download_verified"] is True and row["file_bytes"]==len(storage_repeat.DATA)
             and row["file_sha256"]==storage_repeat.DIGEST and row["denied_downloads"]==2,"storage evidence incomplete")
        if mode=="storage-lifecycle":
            need(row["status"]=="API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED" and row["uploaded"]==row["deleted"]==1
                 and row["independent_sut_verification"]=="REQUIRED","storage API lifecycle incomplete")
    window=feature_window(workload,90 if mode in ("auth","storage-lifecycle") else 60)
    need(capture["kind"]=="REMOTE_SUT_CAPTURE" and capture["status"]=="CAPTURED_REVIEW_REQUIRED"
         and capture["ranked_ready"] is False and capture["capture_seconds"]==FEATURE_CAPTURE_SECONDS
         and capture["error_class"] is None,"incomplete feature capture")
    validate_sampled_inventory(capture)
    before,after=capture["before"],capture["after"]
    v.compare(before,after)
    need(before["platform"]==capture["platform"],"snapshot platform mismatch")
    match_binding(workload["remote_transport"],before["session"],capture["trial_id"])
    samples=capture["samples"]
    need(85<=len(samples)<=140 and 115000<=samples[-1]["wall_ms"]-samples[0]["wall_ms"]<=125000
         and before["observed_unix"]*1000<=samples[0]["wall_ms"]
         and samples[-1]["wall_ms"]<(after["observed_unix"]+1)*1000,"feature capture window not bracketed")
    feature_capture_brackets(samples,window,offset_ms,uncertainty_ms)
    result=align(samples,window,offset_ms,uncertainty_ms)
    return dict(result,kind="REMOTE_FEATURE_SUT_ALIGNMENT",status="REVIEW_REQUIRED",
                platform=workload["platform"],trial_id=capture["trial_id"],mode=mode,
                service_count=before["snapshot"]["service_count"],profile=v.budget(),
                independent_review="REQUIRED",competitive_admission="NOT_ESTABLISHED",
                measurement_scope="whole feature workflow including authorization and cleanup",
                evidence_provenance="OPERATOR_SUPPLIED_NOT_ATTESTED")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="mode",required=True)
    c=sub.add_parser("capture")
    for name in ("sut","generator","target-receipt","probe-receipt","trial-id","out"):
        c.add_argument("--"+name,required=True)
    c.add_argument("--platform",choices=v.PLATFORMS,required=True)
    for name in ("project","original","effective","binary","archive"):
        c.add_argument("--"+name)
    c.add_argument("--pid",type=int)
    c.add_argument("--port",type=int)
    c.add_argument("--confirm-disposable",action="store_true")
    c.add_argument("--feature-window",action="store_true")
    j=sub.add_parser("reconcile")
    for name in ("workload","capture","summary","out"):
        j.add_argument("--"+name,required=True)
    j.add_argument("--clock-offset-ms",required=True,type=int)
    j.add_argument("--clock-uncertainty-ms",required=True,type=int)
    j.add_argument("--confirm-clock-bound",action="store_true")
    j=sub.add_parser("reconcile-feature")
    for name in ("workload","capture","out"): j.add_argument("--"+name,required=True)
    j.add_argument("--clock-offset-ms",required=True,type=int)
    j.add_argument("--clock-uncertainty-ms",required=True,type=int)
    j.add_argument("--confirm-clock-bound",action="store_true")
    args=p.parse_args()
    evidence={"kind":"REMOTE_SUT_CAPTURE" if args.mode=="capture" else "REMOTE_SUT_ALIGNMENT",
              "status":"INCOMPLETE","ranked_ready":False}
    try:
        need(not Path(args.out).resolve().is_relative_to(v.ROOT),"output must be outside checkout")
        if args.mode=="capture":
            capture(args,evidence)
        else:
            need(args.confirm_clock_bound,"independently observed clock bound required")
            workload,wh=read(args.workload)
            raw,rh=read(args.capture)
            if args.mode=="reconcile-feature":
                evidence=reconcile_feature(workload,raw,args.clock_offset_ms,args.clock_uncertainty_ms)
                evidence.update(workload_sha256=wh,capture_sha256=rh)
            else:
                summary,sh=read(args.summary)
                evidence=reconcile(workload,raw,args.clock_offset_ms,args.clock_uncertainty_ms,summary)
                evidence.update(workload_sha256=wh,capture_sha256=rh,summary_sha256=sh)
        v.private_write(args.out,json.dumps(evidence,indent=2,allow_nan=False)+"\n")
        return 0
    except (ValueError,OSError,KeyError,TypeError,AttributeError,ArithmeticError,subprocess.SubprocessError) as exc:
        evidence.update(status="INCOMPLETE",failure_class=type(exc).__name__)
        try:
            if not Path(args.out).resolve().is_relative_to(v.ROOT):
                v.private_write(args.out,json.dumps(evidence,indent=2,allow_nan=False)+"\n")
        except OSError:
            pass
        print("Remote resource evidence incomplete; no admission granted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
