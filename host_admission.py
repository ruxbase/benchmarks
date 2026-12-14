#!/usr/bin/env python3
"""Short read-only host observations; not qualification or competitive admission."""
import argparse
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time

import native_runtime
import resource_envelope

ROOT=Path(__file__).resolve().parent
PROFILE=ROOT/"configs/host-admission.json"
GIB=1024**3
HEX32=re.compile(r"[a-f0-9]{32}")
HEX40=re.compile(r"[a-f0-9]{40}")
HEX64=re.compile(r"[a-f0-9]{64}")
FIELDS=("busy_pct","steal_pct","iowait_pct")
ROLES=("sut","generator")


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def profile():
    value=json.loads(PROFILE.read_text())
    require(value["schema"]==1 and value["status"]=="PROPOSED_OWNER_REVIEW_REQUIRED"
            and value["ranked_ready"] is False and set(value["roles"])==set(ROLES)
            and value["observation_seconds"]==30 and value["sample_seconds"]==5,
            "unexpected host profile")
    return value


def profile_hash():
    return hashlib.sha256(PROFILE.read_bytes()).hexdigest()


def fingerprint(domain,nonce,value):
    require(domain in ("machine","boot") and HEX32.fullmatch(nonce) and HEX32.fullmatch(value),
            "invalid host identity")
    return hashlib.sha256(("ruxbase-host-v1:"+domain+":"+nonce+":"+value).encode()).hexdigest()


def cpu_ticks(raw):
    lines=[line.split() for line in raw.splitlines() if line.startswith("cpu ")]
    require(len(lines)==1 and len(lines[0])>=9,"missing CPU counters")
    fields=lines[0][1:9]
    require(all(x.isdigit() for x in fields),"invalid CPU counters")
    return tuple(map(int,fields))


def interval(a,b):
    require(len(a)==len(b)==8,"invalid CPU sample")
    delta=[y-x for x,y in zip(a,b)]
    total=sum(delta)
    require(all(x>=0 for x in delta) and total>0,"CPU counter reset")
    busy=sum(delta[i] for i in (0,1,2,5,6))
    return dict(zip(FIELDS,[100*busy/total,100*delta[7]/total,100*delta[4]/total]))


def memory(raw):
    fields={}
    for name,key in (("MemTotal","memory_bytes"),("MemAvailable","available_bytes"),("SwapTotal","swap_bytes")):
        rows=re.findall(r"(?m)^"+name+r":\s+([0-9]+) kB\s*$",raw)
        require(len(rows)==1,"memory field missing")
        fields[key]=int(rows[0])*1024
    require(0<fields["memory_bytes"] and 0<=fields["available_bytes"]<=fields["memory_bytes"],
            "invalid memory counters")
    return fields


def command(args,timeout=10):
    p=subprocess.run(args,cwd=ROOT,capture_output=True,text=True,timeout=timeout,check=False)
    require(p.returncode==0,"read-only command failed")
    return p.stdout.strip()


def version(args,pattern):
    if not shutil.which(args[0]):
        return None
    match=re.search(pattern,command(args))
    require(match is not None,"unrecognized tool version")
    return match[1]


def cgroup_observation():
    root=resource_envelope.CG
    mounts=Path("/proc/self/mountinfo").read_text().splitlines()
    full=any(" - cgroup2 " in row and row.split()[3:5]==["/",str(root)] for row in mounts)
    require(full,"full cgroup v2 required")
    leaf=resource_envelope.path_for(os.getpid())
    require(leaf.resolve(strict=True)==leaf and (leaf==root or root in leaf.parents),"invalid cgroup path")
    affinity=len(os.sched_getaffinity(0))
    limits=[]
    memory_limits=[]
    memory_headroom=[]
    current=leaf
    for _ in range(64):
        for filename,parse,dest in (("cpu.max",native_runtime.parse_cpu,limits),
                                    ("memory.max",native_runtime.parse_memory,memory_limits)):
            path=current/filename
            if path.is_file():
                value=parse(path.read_text().strip())
                if value is not None:
                    dest.append(value)
                    if filename=="memory.max":
                        used=int((current/"memory.current").read_text().strip())
                        require(used>=0,"invalid cgroup memory usage")
                        memory_headroom.append(max(0,value-used))
        if current==root:
            break
        current=current.parent
    else:
        raise ValueError("cgroup hierarchy too deep")
    require(affinity>0,"empty CPU affinity")
    controllers=set((root/"cgroup.controllers").read_text().split())
    require({"cpu","memory","cpuset"}<=controllers,"required cgroup controllers missing")
    return (min([Decimal(affinity),*limits]),min(memory_limits) if memory_limits else None,
            min(memory_headroom) if memory_headroom else None)


def issues(row):
    config=profile()
    limits=config["roles"][row["role"]]
    out=[]
    for key,limit,code in (("effective_cpus",limits["min_effective_cpus"],"CPU_CAPACITY"),
                           ("memory_bytes",limits["min_memory_bytes"],"MEMORY_CAPACITY"),
                           ("available_bytes_min",limits["min_available_bytes"],"MEMORY_AVAILABLE"),
                           ("disk_free_bytes",limits["min_disk_free_bytes"],"DISK_FREE")):
        value=row.get(key)
        if type(value) not in (int,float) or not math.isfinite(value) or value<limit:
            out.append(code)
    if type(row.get("swap_bytes")) is not int or row["swap_bytes"]!=0:
        out.append("SWAP_ENABLED_OR_UNKNOWN")
    if type(row.get("docker_container_count")) is not int or row["docker_container_count"]!=0:
        out.append("DOCKER_NOT_EMPTY_OR_UNKNOWN")
    if row.get("full_cgroup_v2") is not True:
        out.append("CGROUP_V2")
    if row.get("tracked_clean") is not True:
        out.append("CHECKOUT_NOT_CLEAN")
    if row.get("architecture")!="x86_64":
        out.append("ARCHITECTURE")
    if not isinstance(row.get("tools"),dict):
        out.append("TOOLS")
    else:
        required=("python","git","docker") if row["role"]=="sut" else ("python","git")
        if any(not isinstance(row["tools"].get(k),str) or not re.fullmatch(r"\d+\.\d+\.\d+",row["tools"][k]) for k in required):
            out.append("TOOLS")
        if row["role"]=="generator" and row["tools"].get("k6")!=config["required_k6_version"]:
            out.append("K6_VERSION")
    samples=row.get("samples")
    if not isinstance(samples,list) or len(samples)!=6 or any(not isinstance(x,dict) or set(x)!=set(FIELDS)
            or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=100 for v in x.values())
            or sum(x.values())>100.000001 for x in samples):
        out.append("CPU_SAMPLE_INCOMPLETE")
    else:
        for field,threshold,code in (("busy_pct","max_busy_pct","BACKGROUND_CPU"),
                                      ("steal_pct","max_steal_pct","CPU_STEAL"),
                                      ("iowait_pct","max_iowait_pct","IO_WAIT")):
            if max(x[field] for x in samples)>config["thresholds"][threshold]:
                out.append(code)
    elapsed=row.get("elapsed_seconds")
    if type(elapsed) not in (int,float) or not math.isfinite(elapsed) or not 30<=elapsed<=35:
        out.append("OBSERVATION_DURATION")
    return out


def collect(role,nonce,directory):
    require(role in ROLES and HEX32.fullmatch(nonce),"invalid role or session nonce")
    require(sys.platform=="linux","Linux required")
    directory=Path(directory).resolve(strict=True)
    require(directory.is_dir(),"existing data directory required")
    result={"schema":1,"kind":"HOST_PREFLIGHT","status":"INCOMPLETE","ranked_ready":False,
            "role":role,"nonce":nonce,"profile_sha256":profile_hash(),"execution":"OPERATOR_LOCAL_READ_ONLY",
            "host_exclusivity":"NOT_ESTABLISHED","network_admission":"NOT_RUN","generator_capacity":"NOT_RUN"}
    try:
        result["source_commit"]=command(["git","rev-parse","HEAD"])
        result["source_tree"]=command(["git","rev-parse","HEAD^{tree}"])
        require(HEX40.fullmatch(result["source_commit"]) and HEX40.fullmatch(result["source_tree"]),"invalid revision")
        result["tracked_clean"]=not command(["git","status","--porcelain","--untracked-files=all"])
        result["machine_fingerprint"]=fingerprint("machine",nonce,Path("/etc/machine-id").read_text().strip())
        result["boot_fingerprint"]=fingerprint("boot",nonce,Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-",""))
        result["architecture"]=platform.machine()
        result["kernel"]=re.match(r"\d+\.\d+\.\d+",platform.release())[0]
        cpu,memcap,headroom=cgroup_observation()
        result.update(effective_cpus=float(cpu),full_cgroup_v2=True)
        result["disk_free_bytes"]=shutil.disk_usage(directory).free
        result["tools"]={"python":".".join(map(str,sys.version_info[:3])),
                         "git":version(["git","--version"],r"git version (\d+\.\d+\.\d+)"),
                         "docker":version(["docker","--version"],r"Docker version (\d+\.\d+\.\d+)"),
                         "k6":version(["k6","version"],r"\bk6 v(\d+\.\d+\.\d+)")}
        def docker_count():
            if not result["tools"]["docker"]:
                require(role=="generator","Docker required on SUT")
                return 0
            lines=command(["docker","--host","unix:///var/run/docker.sock","ps","-aq","--no-trunc"]).splitlines()
            require(all(HEX64.fullmatch(x) for x in lines) and len(set(lines))==len(lines),"invalid Docker inventory")
            return len(lines)
        before_count=docker_count()
        first=memory(Path("/proc/meminfo").read_text())
        result["memory_bytes"]=min(first["memory_bytes"],memcap) if memcap is not None else first["memory_bytes"]
        available=[min(first["available_bytes"],headroom) if headroom is not None else first["available_bytes"]]
        swaps=[first["swap_bytes"]]
        prior=cpu_ticks(Path("/proc/stat").read_text())
        result["samples"]=[]
        result["started_unix"]=int(time.time())
        start=time.monotonic()
        for i in range(1,7):
            time.sleep(max(0,start+i*5-time.monotonic()))
            current=cpu_ticks(Path("/proc/stat").read_text())
            result["samples"].append(interval(prior,current))
            prior=current
            mem=memory(Path("/proc/meminfo").read_text())
            require(mem["memory_bytes"]==first["memory_bytes"],"host memory changed")
            sampled_cpu,sampled_cap,headroom=cgroup_observation()
            require((sampled_cpu,sampled_cap)==(cpu,memcap),"host limits changed")
            available.append(min(mem["available_bytes"],headroom) if headroom is not None else mem["available_bytes"])
            swaps.append(mem["swap_bytes"])
        result["elapsed_seconds"]=time.monotonic()-start
        result["ended_unix"]=int(time.time())
        result["available_bytes_min"]=min(available)
        result["swap_bytes"]=max(swaps)
        result["docker_container_count"]=max(before_count,docker_count())
        require(cgroup_observation()[:2]==(cpu,memcap),"host limits changed")
        require(command(["git","rev-parse","HEAD"])==result["source_commit"] and
                command(["git","rev-parse","HEAD^{tree}"])==result["source_tree"],"checkout changed")
        require(fingerprint("boot",nonce,Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-",""))==
                result["boot_fingerprint"],"host rebooted")
        result["tracked_clean"]=result["tracked_clean"] and not command(["git","status","--porcelain","--untracked-files=all"])
        result["issues"]=issues(result)
        result["status"]="BLOCKED" if result["issues"] else "HOST_PREFLIGHT_REVIEW_REQUIRED"
    except (ValueError,OSError,KeyError,TypeError,AttributeError,ArithmeticError,subprocess.SubprocessError) as exc:
        result.update(status="INCOMPLETE",failure_class=type(exc).__name__)
    return result


def pair(sut,generator,now=None):
    config=profile()
    now=int(time.time()) if now is None else now
    for role,row in zip(ROLES,(sut,generator)):
        require(row.get("schema")==1 and row.get("kind")=="HOST_PREFLIGHT" and row.get("role")==role
                and row.get("status")=="HOST_PREFLIGHT_REVIEW_REQUIRED" and row.get("ranked_ready") is False
                and row.get("execution")=="OPERATOR_LOCAL_READ_ONLY" and row.get("profile_sha256")==profile_hash()
                and row.get("issues")==[] and issues(row)==[],"host evidence not admitted")
        for key,pattern in (("nonce",HEX32),("machine_fingerprint",HEX64),("boot_fingerprint",HEX64),
                            ("source_commit",HEX40),("source_tree",HEX40)):
            require(isinstance(row.get(key),str) and pattern.fullmatch(row[key]),"invalid host evidence identity")
        a,b=row["started_unix"],row["ended_unix"]
        require(type(a) is int and type(b) is int and 29<=b-a<=36
                and 0<=now-b<=config["max_pair_age_seconds"],"stale or invalid host window")
    require(all(sut[k]==generator[k] for k in ("nonce","source_commit","source_tree","profile_sha256")),
            "host evidence session mismatch")
    require(all(sut[k]!=generator[k] for k in ("machine_fingerprint","boot_fingerprint")),
            "same or cloned host identity")
    require(abs(sut["ended_unix"]-generator["ended_unix"])<=config["max_pair_end_skew_seconds"],
            "host observation windows too far apart")
    return {"kind":"HOST_PAIR_PREFLIGHT","status":"DISTINCT_HOST_OBSERVATIONS_REVIEW_REQUIRED","ranked_ready":False,
            "source_commit":sut["source_commit"],"source_tree":sut["source_tree"],"profile_sha256":profile_hash(),
            "distinct_os_identities":True,"physical_host_independence":"NOT_ESTABLISHED",
            "network_admission":"NOT_RUN","generator_capacity":"NOT_RUN","host_exclusivity":"NOT_ESTABLISHED",
            "owner_approval":"REQUIRED","independent_review":"REQUIRED"}


def write(path,result):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
        json.dump(result,f,indent=2,allow_nan=False)
    print(json.dumps(result,indent=2,allow_nan=False))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="mode",required=True)
    c=sub.add_parser("capture")
    c.add_argument("--role",choices=ROLES,required=True)
    c.add_argument("--nonce",required=True)
    c.add_argument("--data-dir",required=True)
    c.add_argument("--out",required=True)
    c.add_argument("--confirm-disposable",action="store_true")
    q=sub.add_parser("pair")
    q.add_argument("--sut",required=True)
    q.add_argument("--generator",required=True)
    q.add_argument("--out",required=True)
    a=p.parse_args()
    try:
        if a.mode=="capture":
            require(a.confirm_disposable,"disposable host confirmation required")
            output=Path(a.out).resolve()
            require(not output.is_relative_to(ROOT),"output must be outside checkout")
            result=collect(a.role,a.nonce,a.data_dir)
        else:
            def read(path):
                path=Path(path)
                require(path.stat().st_size<=65536,"oversized receipt")
                raw=path.read_bytes()
                require(len(raw)<=65536,"oversized receipt")
                return json.loads(raw),hashlib.sha256(raw).hexdigest()
            sut,sut_sha=read(a.sut)
            generator,generator_sha=read(a.generator)
            result=pair(sut,generator)
            result["receipt_sha256"]={"sut":sut_sha,"generator":generator_sha}
        write(a.out,result)
        return 0 if result["status"].endswith("REVIEW_REQUIRED") else 2
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
        print("Host preflight refused; no admission granted.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
