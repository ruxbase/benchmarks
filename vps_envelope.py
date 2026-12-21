#!/usr/bin/env python3
"""Operator-only VPS resource plan and read-only snapshots; no admission or host mutation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import host_admission as h
import link_admission as link
import native_envelope as n
import native_runtime
import platform_envelope as p
import compose_normalize
import resource_envelope as e

PLATFORMS=(*p.PLATFORMS,"trailbase")
STATUS="VPS_RESOURCE_OBSERVED_REVIEW_REQUIRED"
ROOT=Path(__file__).resolve().parent


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def budget():
    candidate=e.load_profile()["competitive_candidate"]
    result={k:candidate[k] for k in ("cpu_cores","memory_bytes","memory_swap_max_bytes")}
    require(result=={"cpu_cores":5,"memory_bytes":6442450944,"memory_swap_max_bytes":0},
            "unexpected candidate budget")
    return result


def unit_text():
    b=budget()
    return ("[Unit]\nDescription=Disposable benchmark shared resource candidate\n"
            "[Slice]\nCPUAccounting=yes\nMemoryAccounting=yes\n"
            f"CPUQuota={b['cpu_cores']*100}%\nMemoryMax={b['memory_bytes']}\nMemorySwapMax=0\n")


def private_write(path,text):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
        f.write(text)


def model_read(path):
    with Path(path).open("rb") as f:
        raw=f.read(4*1024*1024+1)
    require(len(raw)<=4*1024*1024,"oversized compose model")
    return json.loads(raw),hashlib.sha256(raw).hexdigest()


def prepare(out,platform,model_path):
    require((platform is None and model_path is None) or
            (platform in p.PLATFORMS and model_path is not None),"explicit Docker platform/model pair required")
    out=Path(out).resolve()
    require(not out.is_relative_to(ROOT),"plan must be outside checkout")
    overlay=None
    result={"kind":"VPS_RESOURCE_PLAN","status":"OPERATOR_PLAN_ONLY","ranked_ready":False,
            "profile":budget(),"owner_approval":"REQUIRED","host_state_changed":False}
    if platform:
        model,sha=model_read(model_path)
        require(re.fullmatch(r"rbbench-[a-z0-9][a-z0-9_-]{1,54}",model.get("name","")),
                "disposable compose project required")
        overlay=p.overlay(model,platform)
        result.update(platform=platform,project=model["name"],service_count=len(model["services"]),
                      original_model_sha256=sha,overlay_sha256=hashlib.sha256(overlay.encode()).hexdigest())
    text=unit_text()
    result["unit_sha256"]=hashlib.sha256(text.encode()).hexdigest()
    out.mkdir(mode=0o700,exist_ok=False)
    private_write(out/e.SLICE,text)
    if overlay is not None: private_write(out/"resource.override.yml",overlay)
    private_write(out/"plan.json",json.dumps(result,indent=2,allow_nan=False)+"\n")
    return result


def compose_config_in_memory(project_dir,files):
    """Resolved Compose model held in memory only: never written to disk or printed."""
    args=["docker","compose"]+[x for f in files for x in ("-f",f)]+["config","--format","json"]
    proc=subprocess.run(args,cwd=project_dir,capture_output=True,text=True,check=True,timeout=120)
    return json.loads(proc.stdout)


def image_defaults(model):
    """Entrypoint/Cmd of each service's image, read from the local image config (no pulls)."""
    result={}
    for name,svc in model["services"].items():
        image=svc.get("image")
        require(isinstance(image,str) and image,"service image required")
        proc=subprocess.run(["docker","image","inspect","--format","{{json .Config}}",image],
                            capture_output=True,text=True,check=True,timeout=60)
        cfg=json.loads(proc.stdout)
        result[name]={"Entrypoint":cfg.get("Entrypoint"),"Cmd":cfg.get("Cmd")}
    return result


def verify_live(platform,original,project_dir,override):
    """Verify the live resolved model against the envelope. Output carries digests only."""
    require(platform in p.PLATFORMS,"Docker platform required")
    a,ash=model_read(original)
    require(re.fullmatch(r"rbbench-[a-z0-9][a-z0-9_-]{1,54}",a.get("name","")),"disposable project required")
    effective=compose_config_in_memory(project_dir,[original,override])
    defaults=image_defaults(a)
    p.verify_model_normalized(a,effective,platform,image_defaults=defaults)
    redacted=compose_normalize.normalize_effective(a,effective,defaults)
    digest=hashlib.sha256(json.dumps(redacted,sort_keys=True).encode()).hexdigest()
    return {"kind":"VPS_RESOURCE_MODEL_DELTA","status":"RESOURCE_DELTA_REVIEW_REQUIRED",
            "ranked_ready":False,"platform":platform,"project":a["name"],
            "original_model_sha256":ash,"normalized_effective_sha256":digest,
            "service_count":len(redacted["services"]),"profile":budget()}


def verify_model(platform,original,effective):
    require(platform in p.PLATFORMS,"Docker platform required")
    a,ash=model_read(original)
    b,bsh=model_read(effective)
    require(re.fullmatch(r"rbbench-[a-z0-9][a-z0-9_-]{1,54}",a.get("name","")),
            "disposable project required")
    p.verify_model(a,b,platform)
    return {"kind":"VPS_RESOURCE_MODEL_DELTA","status":"RESOURCE_DELTA_REVIEW_REQUIRED",
            "ranked_ready":False,"platform":platform,"project":a["name"],
            "original_model_sha256":ash,"effective_model_sha256":bsh,
            "service_count":len(b["services"]),"profile":budget()}


def guard(confirmed):
    require(confirmed and sys.platform=="linux" and os.environ.get("GITHUB_ACTIONS")!="true"
            and os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted","operator disposable Linux host required")


def live_host(sut):
    nonce=sut["nonce"]
    require(h.fingerprint("machine",nonce,Path("/etc/machine-id").read_text().strip())==sut["machine_fingerprint"]
            and h.fingerprint("boot",nonce,Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-",""))
            ==sut["boot_fingerprint"],"current host differs from SUT receipt")
    require(h.command(["git","rev-parse","HEAD"])==sut["source_commit"]
            and h.command(["git","rev-parse","HEAD^{tree}"])==sut["source_tree"]
            and not h.command(["git","status","--porcelain","--untracked-files=all"]),
            "current checkout differs from SUT receipt")
    cpu,memcap,headroom=h.cgroup_observation()
    memory=h.memory(Path("/proc/meminfo").read_text())
    limits=h.profile()["roles"]["sut"]
    effective_mem=min(memory["memory_bytes"],memcap) if memcap is not None else memory["memory_bytes"]
    require(cpu>=limits["min_effective_cpus"] and effective_mem>=limits["min_memory_bytes"]
            and memory["swap_bytes"]==0,"live SUT resource prerequisites changed")
    # The available-memory threshold was an idle preflight gate, not a
    # requirement while the SUT is consuming its allocated memory.


def session(args):
    sut,sh=link.receipt(args.sut)
    generator,gh=link.receipt(args.generator)
    target,th=link.receipt(args.target_receipt)
    probe,ph=link.receipt(args.probe_receipt)
    identity=link.session_identity(sut,generator,sh,gh)
    reconciled=link.reconcile(target,probe,identity)
    live_host(sut)
    return sut,{**identity,"link_receipt_sha256":{"target":th,"generator":ph},
                "matched_requests":reconciled["matched_requests"],
                "highest_tested_rate":reconciled["highest_tested_rate"],
                "resource_profile_sha256":hashlib.sha256((ROOT/"configs/resource-envelope.json").read_bytes()).hexdigest()}


def validate_snapshot(platform,row):
    require(platform in PLATFORMS and row["platform"]==platform and row["status"]==p.STATUS
            and row["ranked_ready"] is False and row["profile"]==budget()
            and row["cpu_quota_cores"]=="5" and row["memory_max_bytes"]==6442450944
            and row["memory_swap_max_bytes"]==0 and row["unassigned_processes"]==0
            and row["stable_snapshot"] is True and row["no_stricter_cpu_memory_limits_observed"] is True
            and row["effective_cpu_count"]>=5,"invalid VPS resource snapshot")
    expected=p.expected_services(platform) if platform in p.PLATFORMS else {"trailbase"}
    require(set(row["services"])==expected and row["service_count"]==len(expected),"incomplete platform scope")
    require(row["kind"]==("ACTUAL_DOCKER_SHARED_ENVELOPE" if platform in p.PLATFORMS
                          else "ACTUAL_NATIVE_SHARED_ENVELOPE"),"wrong runtime kind")


def capture(args,bind=None):
    # `bind` is a session binder: it defaults to the competitive `session`
    # (which requires passing Link Admission). Only the explicitly isolated
    # exploratory capture supplies a different binder; no CLI exposes it here.
    bind=session if bind is None else bind
    guard(args.confirm_disposable)
    require(args.platform in PLATFORMS and args.phase in ("before","after"),"invalid capture scope")
    sut,binding=bind(args)
    if args.platform in p.PLATFORMS:
        require(args.project and not any((args.binary,args.archive,args.port,args.pid))
                and args.original and args.effective,"Docker model and project required")
        delta=verify_model(args.platform,args.original,args.effective)
        require(delta["project"]==args.project,"model project mismatch")
        snapshot=p._capture(args.platform,args.project,budget())
        identity={"compose_delta":delta}
    else:
        require(not any((args.project,args.original,args.effective)) and args.binary and args.archive
                and args.pid and args.port,"native binary, archive, PID and port required")
        native={}
        native_runtime.capture(args.pid,args.binary,args.archive,args.port,native,confirmed=True)
        snapshot=n._capture(args.pid,native,budget())
        identity={"native_archive_binary_match":native["archive_binary_match"]}
    validate_snapshot(args.platform,snapshot)
    live_host(sut)
    # Bind a second fresh reconciliation after capture, without rereading
    # different evidence as though it were the original session.
    _,again=bind(args)
    require(binding==again,"host/link evidence changed during snapshot")
    return {"kind":"VPS_RESOURCE_OBSERVATION","status":STATUS,"ranked_ready":False,
            "platform":args.platform,"phase":args.phase,"session":binding,
            "observed_unix":int(time.time()),"snapshot":snapshot,"runtime_binding":identity,
            "host_exclusivity":"NOT_ESTABLISHED","owner_approval":"REQUIRED",
            "independent_review":"REQUIRED","competitive_admission":"NOT_ESTABLISHED"}


def compare(before,after):
    for phase,row in (("before",before),("after",after)):
        require(row["kind"]=="VPS_RESOURCE_OBSERVATION" and row["status"]==STATUS
                and row["ranked_ready"] is False and row["phase"]==phase,
                "invalid snapshot phase")
        validate_snapshot(row["platform"],row["snapshot"])
    require(before["platform"]==after["platform"] and before["session"]==after["session"]
            and before.get("runtime_binding")==after.get("runtime_binding")
            and type(before["observed_unix"]) is int and type(after["observed_unix"]) is int
            and 0<=after["observed_unix"]-before["observed_unix"]<=900,
            "snapshot session or chronology mismatch")
    p.check_continuity(before["snapshot"],after["snapshot"])
    return {"kind":"VPS_RESOURCE_CONTINUITY","status":"VPS_RESOURCE_CONTINUITY_REVIEW_REQUIRED",
            "ranked_ready":False,"platform":before["platform"],"profile":budget(),
            "session":before["session"],"same_runtime_generation":True,
            "continuous_monitoring":"NOT_ESTABLISHED","competitive_admission":"NOT_ESTABLISHED",
            "owner_approval":"REQUIRED","independent_review":"REQUIRED"}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="mode",required=True)
    a=sub.add_parser("prepare")
    a.add_argument("--platform",choices=p.PLATFORMS)
    a.add_argument("--model")
    a.add_argument("--out",required=True)
    a=sub.add_parser("verify-model")
    a.add_argument("--platform",choices=p.PLATFORMS,required=True)
    for name in ("original","effective","out"): a.add_argument("--"+name,required=True)
    a=sub.add_parser("verify-live")
    a.add_argument("--platform",choices=p.PLATFORMS,required=True)
    for name in ("original","project-dir","override","out"): a.add_argument("--"+name,required=True)
    a=sub.add_parser("capture")
    a.add_argument("--platform",choices=PLATFORMS,required=True)
    a.add_argument("--phase",choices=("before","after"),required=True)
    for name in ("sut","generator","target-receipt","probe-receipt","out"):
        a.add_argument("--"+name,required=True)
    for name in ("project","original","effective","binary","archive"): a.add_argument("--"+name)
    a.add_argument("--pid",type=int)
    a.add_argument("--port",type=int)
    a.add_argument("--confirm-disposable",action="store_true")
    a=sub.add_parser("compare")
    for name in ("before","after","out"): a.add_argument("--"+name,required=True)
    args=parser.parse_args()
    try:
        if args.mode=="prepare":
            print(json.dumps(prepare(args.out,args.platform,args.model),indent=2))
            return 0
        require(not Path(args.out).resolve().is_relative_to(ROOT),"output must be outside checkout")
        if args.mode=="verify-live":
            result=verify_live(args.platform,args.original,args.project_dir,args.override)
        elif args.mode=="verify-model":
            result=verify_model(args.platform,args.original,args.effective)
        elif args.mode=="capture":
            result=capture(args)
        else:
            before,bh=link.receipt(args.before)
            after,ah=link.receipt(args.after)
            result=compare(before,after)
            result["snapshot_sha256"]={"before":bh,"after":ah}
        h.write(args.out,result)
        return 0
    except (ValueError,OSError,KeyError,TypeError,AttributeError,ArithmeticError,subprocess.SubprocessError) as exc:
        if args.mode=="capture":
            try:
                if not Path(args.out).resolve().is_relative_to(ROOT):
                    h.write(args.out,{"kind":"VPS_RESOURCE_OBSERVATION","status":"INCOMPLETE",
                                     "ranked_ready":False,"platform":args.platform,"phase":args.phase,
                                     "failure_class":type(exc).__name__})
            except OSError:
                pass
        print("Resource observation refused; no admission granted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
