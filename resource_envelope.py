#!/usr/bin/env python3
"""Read-only shared cgroup-v2 envelope checker; hosted synthetic mechanism only."""
import argparse
from decimal import Decimal
import json
import os
from pathlib import Path, PurePosixPath
import re
import time

import native_runtime
import resources

ROOT=Path(__file__).resolve().parent
CG=Path("/sys/fs/cgroup")
SLICE="rbbenchbudget.slice"
PROJECT="rbbench-budget-ci"


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def load_profile():
    value=json.loads((ROOT/"configs/resource-envelope.json").read_text())
    require(value["schema"]==1 and value["ranked_ready"] is False and
            value["status"]=="PROPOSED_OWNER_REVIEW_REQUIRED","unexpected profile")
    require(value["competitive_candidate"]=={"cpu_cores":5,"memory_bytes":6442450944,
            "memory_swap_max_bytes":0,"scope":"whole_stack_shared_parent","generator_inside":False},
            "competitive candidate mismatch")
    require(value["hosted_mechanism_diagnostic"]=={"cpu_cores":2,"memory_bytes":1073741824,
            "memory_swap_max_bytes":0,"scope":"synthetic_only"},"diagnostic profile mismatch")
    require({k:(v["kind"],v["service_count"]) for k,v in value["platforms"].items()}==
            {"ruxbase":("docker",2),"supabase":("docker",11),"appwrite":("docker",20),
             "trailbase":("native",1)},"platform scope mismatch")
    return value


def cpuset(raw):
    cpus=set()
    for item in raw.strip().split(","):
        m=re.fullmatch(r"(\d+)(?:-(\d+))?",item)
        require(m is not None,"invalid cpuset")
        a,b=int(m[1]),int(m[2] or m[1])
        require(0<=a<=b<65536,"invalid cpuset range")
        values=set(range(a,b+1))
        require(not cpus.intersection(values),"overlapping cpuset")
        cpus.update(values)
    return cpus


def pids(path):
    values=(path/"cgroup.procs").read_text().split()
    require(len(values)<=100000 and all(v.isdigit() and int(v)>0 for v in values),"invalid process inventory")
    return {int(v) for v in values}


def no_stricter(path,cpu,memory):
    for filename,parser,limit in (("cpu.max",native_runtime.parse_cpu,cpu),
                                  ("memory.max",native_runtime.parse_memory,memory)):
        file=path/filename
        if file.exists():
            value=parser(file.read_text().strip())
            require(value is None or value>=limit,"stricter nested or ancestor quota")
    f=path/"cpuset.cpus.effective"
    if f.exists():
        require(len(cpuset(f.read_text()))>=cpu,"stricter CPU affinity")


def verify_tree(root,paths,cpu,memory):
    root=Path(root).resolve(strict=True)
    parent=root/SLICE
    require(parent.resolve(strict=True)==parent,"invalid envelope directory")
    require(type(cpu) is int and cpu>0 and type(memory) is int and memory>0,"invalid budget")
    require(native_runtime.parse_cpu((parent/"cpu.max").read_text().strip())==Decimal(cpu),
            "aggregate CPU quota mismatch")
    require(native_runtime.parse_memory((parent/"memory.max").read_text().strip())==memory,
            "aggregate memory limit mismatch")
    require((parent/"memory.swap.max").read_text().strip()=="0","swap must be disabled for candidate")
    require(len(cpuset((parent/"cpuset.cpus.effective").read_text()))>=cpu,"insufficient effective CPUs")
    no_stricter(root,cpu,memory)
    require(paths and len({pid for pid,_ in paths.values()})==len(paths),"invalid member inventory")
    leaves={}
    for name,(pid,path) in paths.items():
        path=Path(path)
        require(type(pid) is int and pid>1 and path.resolve(strict=True)==path and parent in path.parents,
                "member outside shared envelope")
        require(pid in pids(path),"member PID not in reported leaf")
        require(all(path!=x and path not in x.parents and x not in path.parents for x in leaves.values()),
                "overlapping service subtrees")
        leaves[name]=path
    groups=[parent]+[p for p in parent.rglob("*") if p.is_dir()]
    require(len(groups)<=1024,"excessive cgroup inventory")
    process_count=0
    for path in groups:
        require(path.resolve(strict=True)==path,"unexpected cgroup link")
        no_stricter(path,cpu,memory)
        current=pids(path)
        if current:
            owners=[name for name,leaf in leaves.items() if path==leaf or leaf in path.parents]
            require(len(owners)==1,"unassigned process in shared envelope")
            process_count+=len(current)
    return {"status":"SHARED_ENVELOPE_OBSERVED_REVIEW_REQUIRED","ranked_ready":False,
            "service_count":len(paths),"cpu_quota_cores":str(cpu),"memory_max_bytes":memory,
            "memory_swap_max_bytes":0,"effective_cpu_count":len(cpuset((parent/"cpuset.cpus.effective").read_text())),
            "process_count":process_count,"no_stricter_cpu_memory_limits_observed":True,
            "unassigned_processes":0}


def path_for(pid):
    require(type(pid) is int and pid>1,"invalid PID")
    proc=Path("/proc")/str(pid)
    raw=(proc/"cgroup").read_text().splitlines()
    paths=[x[3:] for x in raw if x.startswith("0::")]
    require(len(paths)==1,"unified cgroup required")
    rel=PurePosixPath(paths[0])
    require(rel.is_absolute() and ".." not in rel.parts,"invalid cgroup path")
    return CG.joinpath(*rel.parts[1:])


def docker_members(deadline):
    ids=resources.identify(PROJECT,deadline)
    require(sorted(v["service"] for v in ids.values())==["api","db"],"synthetic service membership mismatch")
    all_ids=resources.docker(deadline,"ps","-aq","--no-trunc").splitlines()
    require(set(all_ids)==set(ids),"unexpected Docker container")
    members={}
    for cid,row in ids.items():
        pid=int(resources.docker(deadline,"inspect","--format","{{.State.Pid}}",cid))
        members[row["service"]]=(pid,path_for(pid))
    return members


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mode",choices=("docker","native"),required=True)
    p.add_argument("--pid",type=int)
    p.add_argument("--out",required=True)
    a=p.parse_args()
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted diagnostic required")
    profile=load_profile()["hosted_mechanism_diagnostic"]
    require(any(" - cgroup2 " in row and row.split()[3:5]==["/",str(CG)]
                for row in Path("/proc/self/mountinfo").read_text().splitlines()),"full cgroup v2 hierarchy required")
    require(CG/SLICE not in path_for(os.getpid()).parents and path_for(os.getpid())!=CG/SLICE,
            "checker must be outside SUT envelope")
    result={"kind":"SYNTHETIC_SHARED_RESOURCE_ENVELOPE","status":"INCOMPLETE","ranked_ready":False,
            "mode":a.mode,"actual_platform_admission":"NOT_RUN"}
    deadline=time.monotonic()+30
    def members():
        if a.mode=="docker":
            require(a.pid is None,"unexpected native PID")
            return docker_members(deadline)
        require(a.pid is not None,"native PID required")
        native_runtime.own_process(Path("/proc")/str(a.pid))
        require(not resources.docker(deadline,"ps","-aq").strip(),"unexpected Docker container")
        return {"native":(a.pid,path_for(a.pid))}
    try:
        first=members()
        generations={name:native_runtime.generation(Path("/proc")/str(pid)) for name,(pid,_) in first.items()}
        snapshot=verify_tree(CG,first,profile["cpu_cores"],profile["memory_bytes"])
        require(members()==first and generations=={name:native_runtime.generation(Path("/proc")/str(pid))
                for name,(pid,_) in first.items()},"member generation changed")
        require(verify_tree(CG,first,profile["cpu_cores"],profile["memory_bytes"])==snapshot,
                "envelope snapshot changed")
        result.update(snapshot,stable_snapshot=True)
    finally:
        with Path(a.out).open("x") as f:
            json.dump(result,f,indent=2,allow_nan=False)
        print(json.dumps(result,indent=2,allow_nan=False))


if __name__=="__main__":
    main()
