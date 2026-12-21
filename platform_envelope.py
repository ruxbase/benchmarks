#!/usr/bin/env python3
"""Opt-in hosted full Docker stack envelope, never competitive admission."""
import argparse
import copy
import json
import os
from pathlib import Path
import re
import time

import compose_normalize
import native_runtime
import resource_envelope as e
import resources
import registry_provenance

PARENT=e.SLICE
PROFILE={"cpu_cores":3,"memory_bytes":6442450944,"memory_swap_max_bytes":0}
STATUS="ACTUAL_STACK_ENVELOPE_OBSERVED_REVIEW_REQUIRED"
HARD=("cpus","cpu_quota","cpu_period","cpuset","mem_limit","memswap_limit")
PLATFORMS=("ruxbase","supabase","appwrite")


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def enabled():
    value=os.environ.get("BENCH_SHARED_ENVELOPE","false")
    require(value in ("true","false"),"invalid envelope flag")
    if value=="true":
        require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
                "shared envelope requires fresh hosted runner")
    return value=="true"


def expected_services(platform):
    require(platform in PLATFORMS,"unsupported Docker platform")
    rows=registry_provenance.load_chain_candidate()["services"]
    expected={key.split("/",1)[1] for key in rows if key.startswith(platform+"/")}
    if platform=="ruxbase":
        expected.add("app")
    require(len(expected)==e.load_profile()["platforms"][platform]["service_count"],"invalid expected topology")
    return expected


def transform(model,platform):
    require(set(model["services"])==expected_services(platform),"full platform topology required")
    result=copy.deepcopy(model)
    for svc in result["services"].values():
        require(not svc.get("cgroup_parent"),"unexpected preexisting parent")
        require(not svc.get("profiles") and svc.get("scale",1)==1 and (svc.get("deploy") or {}).get("replicas",1)==1,
                "unexpected profile or replica")
        for key in HARD:
            svc.pop(key,None)
        deploy=svc.get("deploy",{})
        resources_=deploy.get("resources",{})
        limits=resources_.get("limits",{})
        for key in ("cpus","memory"):
            limits.pop(key,None)
        if not limits:
            resources_.pop("limits",None)
        if not resources_:
            deploy.pop("resources",None)
        if not deploy:
            svc.pop("deploy",None)
        svc["cgroup_parent"]=PARENT
    return result


def canonical(model):
    result=copy.deepcopy(model)
    for svc in result["services"].values():
        deploy=svc.get("deploy",{})
        resources_=deploy.get("resources",{})
        if not resources_.get("limits"):
            resources_.pop("limits",None)
        if not resources_.get("reservations"):
            resources_.pop("reservations",None)
        if not resources_:
            deploy.pop("resources",None)
        if not deploy:
            svc.pop("deploy",None)
    return result


def verify_model(original,actual,platform):
    require(canonical(transform(original,platform))==canonical(actual),"unexpected resolved Compose resource delta")


def verify_model_normalized(original,actual,platform,image_defaults=None):
    """Compose-normalized comparison for the explicit verify-live path only; canonical callers use verify_model."""
    expected=compose_normalize.long_form_expected(transform(original,platform))
    observed=compose_normalize.normalize_effective(original,actual,image_defaults)
    require(canonical(expected)==canonical(observed),"unexpected resolved Compose resource delta")


def overlay(model,platform):
    transform(model,platform)
    lines=["services:"]
    for name,svc in sorted(model["services"].items()):
        require(re.fullmatch(r"[a-zA-Z0-9_.-]+",name),"invalid service name")
        lines.extend([f"  {name}:",f"    cgroup_parent: {PARENT}"])
        for key in HARD:
            if key in svc:
                lines.append(f"    {key}: !reset null")
        limits=svc.get("deploy",{}).get("resources",{}).get("limits",{})
        keys=[k for k in ("cpus","memory") if k in limits]
        if keys:
            lines.extend(["    deploy:","      resources:","        limits:"])
            lines.extend(f"          {k}: !reset null" for k in keys)
    return "\n".join(lines)+"\n"


def capture(platform,project):
    require(enabled(),"explicit hosted envelope required")
    return _capture(platform,project,PROFILE)


def _capture(platform,project,profile):
    """Shared read-only implementation; callers enforce their execution guard."""
    require(re.fullmatch(r"rbbench-[a-z0-9][a-z0-9_-]{1,54}",project),"invalid project")
    require(resources.docker(time.monotonic()+10,"info","--format","{{.CgroupDriver}}")=="systemd",
            "systemd Docker cgroup driver required")
    require(any(" - cgroup2 " in row and row.split()[3:5]==["/",str(e.CG)]
                for row in Path("/proc/self/mountinfo").read_text().splitlines()),"full cgroup v2 hierarchy required")
    caller=e.path_for(os.getpid())
    require(caller!=e.CG/e.SLICE and e.CG/e.SLICE not in caller.parents,"checker inside SUT envelope")
    expected=expected_services(platform)
    deadline=time.monotonic()+90
    def members():
        ids=resources.identify(project,deadline)
        require(sorted(row["service"] for row in ids.values())==sorted(expected),"runtime service scope mismatch")
        require(set(resources.docker(deadline,"ps","-aq","--no-trunc").splitlines())==set(ids),
                "unassigned Docker container")
        details={}
        paths={}
        for cid,row in ids.items():
            name=row["service"]
            pid=int(resources.docker(deadline,"inspect","--format","{{.State.Pid}}",cid))
            parent=resources.docker(deadline,"inspect","--format","{{.HostConfig.CgroupParent}}",cid)
            require(parent==PARENT,"container parent mismatch")
            paths[name]=(pid,e.path_for(pid))
            details[name]={"container_id":cid,"pid":pid,
                           "start_ticks":native_runtime.generation(Path("/proc")/str(pid)),
                           "image_id":row["image_id"]}
        return details,paths
    first,paths=members()
    snapshot=e.verify_tree(e.CG,paths,profile["cpu_cores"],profile["memory_bytes"])
    require(members()==(first,paths),"platform membership changed")
    second=e.verify_tree(e.CG,paths,profile["cpu_cores"],profile["memory_bytes"])
    require({k:v for k,v in snapshot.items() if k!="process_count"}==
            {k:v for k,v in second.items() if k!="process_count"},"resource envelope changed")
    return {**second,"kind":"ACTUAL_DOCKER_SHARED_ENVELOPE","status":STATUS,"platform":platform,
            "profile":profile,"services":first,"stable_snapshot":True,
            "competitive_profile_verified":False,"host_exclusivity":"NOT_ESTABLISHED",
            "generator_admission":"NOT_ESTABLISHED"}


def check_continuity(before,after):
    require(before["status"]==after["status"]==STATUS and before["ranked_ready"] is False
            and after["ranked_ready"] is False,"invalid envelope receipt")
    require({k:v for k,v in before.items() if k!="process_count"}==
            {k:v for k,v in after.items() if k!="process_count"},"platform envelope or generation changed")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform",choices=PLATFORMS,required=True)
    parser.add_argument("--project",required=True)
    parser.add_argument("--out",required=True)
    a=parser.parse_args()
    result={"status":"INCOMPLETE","ranked_ready":False,"platform":a.platform}
    try:
        result=capture(a.platform,a.project)
    finally:
        with Path(a.out).open("x") as f:
            json.dump(result,f,indent=2,allow_nan=False)
        print(json.dumps(result,indent=2,allow_nan=False))


if __name__=="__main__":
    main()
