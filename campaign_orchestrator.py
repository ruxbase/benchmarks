#!/usr/bin/env python3
"""Operator-stepped private diagnostic campaign; competitive execution stays disabled."""
import argparse
from contextlib import contextmanager
import copy
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

import campaign_trial as trial
import competitive_plan as plan
import competitive_runner as runner
import host_admission as host
import link_admission as link
import remote_resources as resources
import vps_envelope as v

ROOT=Path(__file__).resolve().parent
MODES={"B02":"mixed","B03":"query","B04":"auth","B05":"realtime","B07":"read","B08":"storage-lifecycle"}


def need(ok,msg):
    if not ok: raise ValueError(msg)


def hexstr(value,n):
    return isinstance(value,str) and re.fullmatch(r"[a-f0-9]{"+str(n)+"}",value) is not None


def new_session(order,nonce,commit,tree,mono,wall):
    need(hexstr(nonce,32) and hexstr(commit,40) and hexstr(tree,40),"invalid campaign identity")
    contract=plan.compile_plan(order)
    slots=[]
    for s in contract["stages"]:
        if s["scenario"] in MODES and s["disposition"]!="NOT_EQUIVALENT":
            mode=MODES[s["scenario"]]
            budget=trial.BUDGET[mode]
            need(budget<=s["budget_seconds"],"diagnostic slot exceeds stage reservation")
            slots.append({"platform":s["platform"],"scenario":s["scenario"],"mode":mode,
                          "budget_seconds":budget,"state":"NOT_RUN"})
    total=sum(s["budget_seconds"] for s in slots)
    cap=total+contract["overhead_seconds"]
    need(len(slots)==22 and total==2310 and cap<=plan.CAP,"unexpected diagnostic budget")
    return {"schema":1,"kind":"PRIVATE_DIAGNOSTIC_ORCHESTRATION","status":"ACTIVE","ranked_ready":False,
            "competitive_admission":"HOLD","actual_competitive_workloads":0,"competitive_cap_seconds":plan.CAP,
            "diagnostic_reserved_seconds":total,"diagnostic_cap_seconds":cap,"overhead_budget_seconds":contract["overhead_seconds"],
            "nonce":nonce,"source_commit":commit,"source_tree":tree,"started_monotonic":mono,"started_unix_ms":wall,
            "plan_sha256":runner.digest(contract),"platform_order":contract["platform_order"],"stages":contract["stages"],
            "slots":slots,"required_gates":contract["required_gates"],"platform_activation":"OPERATOR_REQUIRED",
            "continuous_exclusivity":"NOT_ESTABLISHED","fixture_reuse":"NOT_AUTHORIZED",
            "provenance":"OPERATOR_SUPPLIED_NOT_ATTESTED"}


def abort(j,reason):
    for slot in j["slots"]:
        if slot["state"]=="RESERVED": slot["state"]="ABORTED"
    j.update(status="INCOMPLETE",stop_reason=reason)


def check_time(j,mono,wall):
    if j["status"]!="ACTIVE": return False
    elapsed=mono-j["started_monotonic"]
    if not math.isfinite(elapsed) or elapsed<0 or abs(wall-j["started_unix_ms"]-elapsed*1000)>1000:
        abort(j,"CLOCK_DISCONTINUITY")
        return False
    if elapsed>=j["diagnostic_cap_seconds"]:
        abort(j,"DEADLINE")
        return False
    return True


def reserve(j,mono,wall,trial_id):
    need(check_time(j,mono,wall),"campaign inactive or expired")
    need(not any(s["state"]=="RESERVED" for s in j["slots"]),"one outstanding trial only")
    need(hexstr(trial_id,32) and all(s.get("trial_id")!=trial_id for s in j["slots"]),"trial ID reused")
    slot=next((s for s in j["slots"] if s["state"]=="NOT_RUN"),None)
    need(slot is not None,"no remaining trial")
    if mono+slot["budget_seconds"]>j["started_monotonic"]+j["diagnostic_cap_seconds"]:
        abort(j,"INSUFFICIENT_REMAINING_BUDGET")
        raise ValueError("insufficient remaining campaign budget")
    slot.update(state="RESERVED",trial_id=trial_id,reserved_unix_ms=wall,reserved_monotonic=mono,
                execution_state="NOT_RUN",deadline_monotonic=mono+slot["budget_seconds"])
    return slot


def accept(j,e,mono,wall):
    need(check_time(j,mono,wall),"campaign inactive or expired")
    pending=[s for s in j["slots"] if s["state"]=="RESERVED"]
    need(len(pending)==1,"no unique reservation")
    s=pending[0]
    need(all(e[k]==s[k] for k in ("platform","mode","trial_id")) and
         all(e[k]==j[k] for k in ("source_commit","source_tree","nonce")),"wrong reserved trial")
    need(set(e["host_pair"])=={"sut_machine","sut_boot","generator_machine","generator_boot"}
         and all(hexstr(x,64) for x in e["host_pair"].values())
         and e["host_pair"]["sut_machine"]!=e["host_pair"]["generator_machine"]
         and e["host_pair"]["sut_boot"]!=e["host_pair"]["generator_boot"],"invalid host identities")
    for k in ("fixture_sha256","journal_sha256","reconciliation_sha256"):
        need(hexstr(e[k],64),"invalid evidence hash")
    need(j.get("host_pair",e["host_pair"])==e["host_pair"]
         and j.get("fixture_sha256",e["fixture_sha256"])==e["fixture_sha256"],"campaign host or fixture changed")
    start,end=e["start_unix_ms"],e["end_unix_ms"]
    seconds=e["workload_elapsed_seconds"]
    need(type(start) is int and type(end) is int and s["reserved_unix_ms"]<=start<end<=wall
         and start>=j.get("last_window_end_unix_ms",0)
         and type(seconds) in (int,float) and math.isfinite(seconds)
         and (end-start)/1000<=seconds+0.25 and 0<seconds<=s["budget_seconds"]
         and seconds<=mono-s["reserved_monotonic"]+0.25,"invalid measured interval")
    need(all(x.get("journal_sha256")!=e["journal_sha256"] and
             x.get("reconciliation_sha256")!=e["reconciliation_sha256"] for x in j["slots"]),"replayed evidence")
    s.update(state="CONTENT_MATCH_REVIEW_REQUIRED",**{k:e[k] for k in
             ("journal_sha256","reconciliation_sha256","start_unix_ms","end_unix_ms","workload_elapsed_seconds")})
    j.update(host_pair=e["host_pair"],fixture_sha256=e["fixture_sha256"],last_window_end_unix_ms=end)
    work=sum(x.get("workload_elapsed_seconds",0) for x in j["slots"])
    overhead=max(0,mono-j["started_monotonic"]-work)
    j.update(workload_elapsed_seconds=work,overhead_elapsed_seconds=overhead)
    if overhead>j["overhead_budget_seconds"]:
        abort(j,"OVERHEAD_BUDGET_EXCEEDED")
    elif all(x["state"]=="CONTENT_MATCH_REVIEW_REQUIRED" for x in j["slots"]):
        j["status"]="DIAGNOSTIC_CONTENT_COMPLETE_REVIEW_REQUIRED"


@contextmanager
def lock(root):
    fd=os.open(root/"campaign.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def live_identity():
    return (host.command(["git","rev-parse","HEAD"]),host.command(["git","rev-parse","HEAD^{tree}"]),
            Path("/proc/sys/kernel/random/boot_id").read_text().strip())


def execute_reserved(root,j,a,out):
    """Called under controller lock; no nested process group around trial.run."""
    mono,wall=now()
    need(check_time(j,mono,wall),"campaign expired")
    pending=[s for s in j["slots"] if s["state"]=="RESERVED"]
    need(len(pending)==1,"no unique reservation")
    slot=pending[0]
    need(all(getattr(a,k)==slot[k] for k in ("platform","mode","trial_id"))
         and slot["execution_state"]=="NOT_RUN","reservation mismatch or already launched")
    deadline=min(slot["deadline_monotonic"],j["started_monotonic"]+j["diagnostic_cap_seconds"])
    if mono>=deadline-1:
        abort(j,"RESERVATION_EXPIRED")
        runner.save(root,j)
        raise ValueError("reservation expired")
    slot["execution_state"]="STARTED"
    runner.save(root,j)
    try:
        result=trial.run(a,out,absolute_deadline=deadline)
        slot["execution_state"]=result["status"]
        end_mono,end_wall=now()
        if not check_time(j,end_mono,end_wall):
            pass
        elif result["status"]!="WORKLOAD_OBSERVED_REVIEW_REQUIRED" or end_mono>=deadline:
            abort(j,"WORKLOAD_INCOMPLETE")
        else:
            saved,sha=resources.read(Path(out)/"campaign.json")
            need(saved==result and result["trial_id"]==slot["trial_id"]
                 and result["binding"]["source_commit"]==j["source_commit"]
                 and result["binding"]["source_tree"]==j["source_tree"],"executed trial identity mismatch")
            slot["executed_journal_sha256"]=sha
        return result
    except BaseException:
        if slot["execution_state"]=="STARTED": slot["execution_state"]="INTERRUPTED"
        abort(j,"WORKLOAD_INTERRUPTED_OR_INVALID")
        raise
    finally:
        runner.save(root,j)


def read_evidence(a,j):
    root=Path(a.trial_dir).resolve()
    journal,jh=resources.read(root/"campaign.json")
    pending=[s for s in j["slots"] if s["state"]=="RESERVED"]
    need(len(pending)==1 and pending[0]["execution_state"]=="WORKLOAD_OBSERVED_REVIEW_REQUIRED"
         and pending[0]["executed_journal_sha256"]==jh,"trial must be executed through reservation")
    mode=journal["mode"]
    relative="workload/receipt.json" if mode in trial.HTTP else "feature.json"
    need(journal["workload_file"]==relative,"unexpected receipt path")
    row,rh=resources.read(root/relative)
    capture,ch=resources.read(a.capture)
    raw,sh=resources.read(root/"workload/trial-1.json") if mode in trial.HTTP else (None,None)
    ph=trial.hash_file(root/"workload/plan.json") if mode in trial.HTTP else None
    witness,wh=resources.read(a.storage_witness) if a.storage_witness else (None,None)
    sut,suth=link.receipt(a.sut)
    generator,genh=link.receipt(a.generator)
    binding=journal["binding"]
    need(binding["host_receipt_sha256"]=={"sut":suth,"generator":genh},"host receipt hash mismatch")
    # Historical preflight freshness evaluated at observed capture start, not collection time.
    host.pair(sut,generator,now=capture["before"]["observed_unix"])
    need(sut["nonce"]==generator["nonce"]==j["nonce"],"campaign nonce changed")
    need(all(sut[k]==generator[k]==binding[k]==j[k] for k in ("source_commit","source_tree")),"source identity changed")
    need(host.fingerprint("boot",j["nonce"],Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-",""))
         ==generator["boot_fingerprint"] and
         host.fingerprint("machine",j["nonce"],Path("/etc/machine-id").read_text().strip())==generator["machine_fingerprint"],
         "current generator differs from evidence")
    result=trial.reconcile(journal,row,rh,capture,a.clock_offset_ms,a.clock_uncertainty_ms,
                           raw=raw,plan_hash=ph,scan=a.post_scan,witness=witness)
    result.update(journal_sha256=jh,capture_sha256=ch,summary_sha256=sh,plan_sha256=ph,witness_sha256=wh)
    window=result["resources"]["generator_window"]
    return {"platform":journal["platform"],"mode":mode,"trial_id":journal["trial_id"],
            "source_commit":binding["source_commit"],"source_tree":binding["source_tree"],"nonce":sut["nonce"],
            "host_pair":{"sut_machine":sut["machine_fingerprint"],"sut_boot":sut["boot_fingerprint"],
                         "generator_machine":generator["machine_fingerprint"],"generator_boot":generator["boot_fingerprint"]},
            "fixture_sha256":runner.digest(row["fixture"]),"journal_sha256":jh,"reconciliation_sha256":runner.digest(result),
            "start_unix_ms":window["start_unix_ms"],"end_unix_ms":window["end_unix_ms"],
            "workload_elapsed_seconds":journal["elapsed_seconds"]},result


def persist_record(root,j,evidence,result,mono,wall):
    # Do not advance the authoritative journal before the reconciliation
    # artifact is durably written. An orphan artifact is not an accepted slot.
    candidate=copy.deepcopy(j)
    accept(candidate,evidence,mono,wall)
    need(runner.digest(result)==evidence["reconciliation_sha256"],"reconciliation digest differs")
    v.private_write(root/(evidence["trial_id"]+".reconciled.json"),json.dumps(result,indent=2,allow_nan=False)+"\n")
    runner.save(root,candidate)
    return candidate


def now():
    return time.monotonic(),time.time_ns()//1000000


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    for action in ("init","reserve","run","record","abort"):
        cmd=sub.add_parser(action)
        cmd.add_argument("--session",required=True)
        cmd.add_argument("--confirm-disposable",action="store_true")
        if action=="init":
            cmd.add_argument("--order",type=lambda x:x.split(","))
            cmd.add_argument("--nonce",required=True)
        if action=="run":
            for name in ("local","peer","sut","generator","target-receipt","probe-receipt","key-file","dataset","trial-id","out"):
                cmd.add_argument("--"+name,required=True)
            cmd.add_argument("--platform",choices=plan.PLATFORMS,required=True)
            cmd.add_argument("--mode",choices=(*trial.HTTP,*trial.FEATURES),required=True)
            cmd.add_argument("--port",type=int,required=True)
            cmd.add_argument("--credentials")
            cmd.add_argument("--confirm-trusted-private-network",action="store_true")
            cmd.add_argument("--allow-mutations",action="store_true")
            cmd.set_defaults(hosted=False)
        if action=="record":
            for name in ("trial-dir","capture","sut","generator"):
                cmd.add_argument("--"+name,required=True)
            for name in ("post-scan","storage-witness"):
                cmd.add_argument("--"+name)
            cmd.add_argument("--clock-offset-ms",type=int,required=True)
            cmd.add_argument("--clock-uncertainty-ms",type=int,required=True)
            cmd.add_argument("--confirm-clock-bound",action="store_true")
    a=p.parse_args()
    try:
        v.guard(a.confirm_disposable)
        root=Path(a.session).resolve()
        need(not root.is_relative_to(ROOT),"private campaign directory required")
        commit,tree,boot=live_identity()
        need(not host.command(["git","status","--porcelain","--untracked-files=all"]),"clean checkout required")
        if a.action=="init":
            root.mkdir(mode=0o700,parents=False,exist_ok=False)
            with lock(root):
                j=new_session(a.order or plan.PLATFORMS,a.nonce,commit,tree,*now())
                j["controller_boot_sha256"]=hashlib.sha256(boot.encode()).hexdigest()
                runner.save(root,j)
            return 0
        with lock(root):
            j,_=resources.read(root/"campaign.json")
            need(j["kind"]=="PRIVATE_DIAGNOSTIC_ORCHESTRATION" and j["ranked_ready"] is False
                 and j["competitive_admission"]=="HOLD" and j["source_commit"]==commit and j["source_tree"]==tree
                 and j["controller_boot_sha256"]==hashlib.sha256(boot.encode()).hexdigest(),
                 "campaign controller identity changed")
            if a.action=="abort":
                need(j["status"]=="ACTIVE","campaign inactive")
                abort(j,"OPERATOR_ABORTED")
                runner.save(root,j)
                return 0
            need(j["status"]=="ACTIVE","campaign inactive")
            try:
                need(check_time(j,*now()),"campaign expired")
                if a.action=="reserve":
                    s=reserve(j,*now(),secrets.token_hex(16))
                    runner.save(root,j)
                    print(json.dumps(s,indent=2))
                    return 0
                if a.action=="run":
                    result=execute_reserved(root,j,a,a.out)
                    print(j["status"])
                    return 0 if j["status"]=="ACTIVE" and result["status"]=="WORKLOAD_OBSERVED_REVIEW_REQUIRED" else 2
                need(a.confirm_clock_bound,"explicit clock bound required")
                evidence,result=read_evidence(a,j)
                j=persist_record(root,j,evidence,result,*now())
                print(j["status"])
                return 0 if j["status"]!="INCOMPLETE" else 2
            except (ValueError,OSError,KeyError,TypeError,AttributeError,ArithmeticError,subprocess.SubprocessError):
                if a.action=="record" and j["status"]=="ACTIVE": abort(j,"EVIDENCE_REJECTED")
                runner.save(root,j)
                raise
    except (ValueError,OSError,KeyError,TypeError,AttributeError,ArithmeticError,subprocess.SubprocessError):
        print("Campaign handoff refused; inspect private journal. No competitive admission.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
