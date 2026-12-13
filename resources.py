#!/usr/bin/env python3
"""Bounded, read-only Docker Compose project resource telemetry."""
import argparse
import datetime
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

UNITS={"B":1,"kB":1000,"MB":1000**2,"GB":1000**3,"TB":1000**4,
       "KiB":1024,"MiB":1024**2,"GiB":1024**3,"TiB":1024**4}


def byte_value(text):
    match=re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(B|kB|MB|GB|TB|KiB|MiB|GiB|TiB)",text.strip())
    if not match:
        raise ValueError("invalid Docker memory sample")
    value=float(match[1])*UNITS[match[2]]
    if not math.isfinite(value):
        raise ValueError("invalid Docker memory sample")
    return round(value)


def parse_stats(lines, identities):
    result={}
    for line in lines.splitlines():
        row=json.loads(line)
        container=row.get("ID")
        if not isinstance(container,str) or not re.fullmatch(r"[a-f0-9]{12,64}",container):
            raise ValueError("invalid stats container ID")
        matches=[i for i in identities if i.startswith(container)]
        if len(matches)!=1 or matches[0] in result:
            raise ValueError("unexpected or repeated container")
        cpu=row["CPUPerc"]
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?%",cpu):
            raise ValueError("invalid CPU sample")
        memory,limit=row["MemUsage"].split("/")
        result[matches[0]]={"cpu_percent":float(cpu[:-1]),"memory_bytes":byte_value(memory),"memory_limit_bytes":byte_value(limit)}
    if set(result)!=set(identities):
        raise ValueError("incomplete stack sample")
    return result


def docker(deadline,*args):
    remaining=deadline-time.monotonic()
    if remaining<=0:
        raise TimeoutError("collection deadline")
    return subprocess.run(["docker","--host","unix:///var/run/docker.sock",*args],
                          capture_output=True,text=True,timeout=min(10,remaining),check=True).stdout.strip()


def identify(project,deadline):
    ids=docker(deadline,"ps","-a","--no-trunc","--filter",f"label=com.docker.compose.project={project}","--format","{{.ID}}").splitlines()
    if not ids or any(not re.fullmatch(r"[a-f0-9]{64}",i) for i in ids) or len(set(ids))!=len(ids):
        raise ValueError("empty or invalid project membership")
    identities={}
    # Restrict inspect output to nonsecret fields; never capture environment.
    template='{"service":{{json (index .Config.Labels "com.docker.compose.service")}},"running":{{json .State.Running}},"image_id":{{json .Image}},"nano_cpus":{{json .HostConfig.NanoCpus}},"cpu_quota":{{json .HostConfig.CpuQuota}},"cpu_period":{{json .HostConfig.CpuPeriod}},"memory_limit":{{json .HostConfig.Memory}}}'
    for cid in ids:
        entry=json.loads(docker(deadline,"inspect","--format",template,cid))
        if not entry["running"] or not isinstance(entry["service"],str) or not re.fullmatch(r"[A-Za-z0-9_.-]+",entry["service"]):
            raise ValueError("project includes stopped/unidentified service")
        if not re.fullmatch(r"sha256:[a-f0-9]{64}",entry["image_id"]):
            raise ValueError("invalid image ID")
        digests=json.loads(docker(deadline,"image","inspect","--format","{{json .RepoDigests}}",entry["image_id"]))
        entry["repo_digests"]=[d for d in (digests or []) if isinstance(d,str) and re.fullmatch(r"[A-Za-z0-9._:/-]+@sha256:[a-f0-9]{64}",d)]
        identities[cid]=entry
    return identities


def collect(project,expected,output,duration=15,interval=2,confirmed=False):
    if not confirmed or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{2,63}",project):
        raise ValueError("explicit disposable project required")
    if type(duration) is not int or not 10<=duration<=120 or type(interval) is not int or not 2<=interval<=10:
        raise ValueError("invalid bounded sampling window")
    if not expected or len(set(expected))!=len(expected) or any(not re.fullmatch(r"[A-Za-z0-9_.-]+",x) for x in expected):
        raise ValueError("explicit unique service inventory required")
    output=Path(output)
    # A private evidence file is created before measurements. Partial samples
    # are retained if any service disappears or a command fails.
    with os.fdopen(os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w",encoding="utf-8") as f:
        def emit(row):
            f.write(json.dumps(row,sort_keys=True,allow_nan=False)+"\n")
            f.flush()
        status="INCOMPLETE"
        count=0
        try:
            setup_deadline=time.monotonic()+30
            ids=identify(project,setup_deadline)
            if sorted(x["service"] for x in ids.values())!=sorted(expected):
                raise ValueError("runtime membership differs from expected services (replicas/init jobs unsupported)")
            emit({"type":"inventory","project":project,"containers":ids,"ranked_ready":False})
            start=time.monotonic()
            deadline=start+duration
            while time.monotonic()<deadline-1:
                current=docker(deadline,"ps","-a","--no-trunc","--filter",f"label=com.docker.compose.project={project}","--format","{{.ID}}").splitlines()
                if set(current)!=set(ids):
                    raise ValueError("project membership changed")
                raw=docker(deadline,"stats","--no-stream","--no-trunc","--format","{{json .}}",*sorted(ids))
                stats=parse_stats(raw,ids)
                emit({"type":"sample","utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      "elapsed_seconds":round(time.monotonic()-start,3),"containers":stats,
                      "stack_cpu_percent":sum(x["cpu_percent"] for x in stats.values()),
                      "stack_memory_bytes":sum(x["memory_bytes"] for x in stats.values())})
                count+=1
                remaining=deadline-time.monotonic()
                if remaining<=interval+1:
                    break
                time.sleep(interval)
            if set(docker(time.monotonic()+10,"ps","-a","--no-trunc","--filter",f"label=com.docker.compose.project={project}","--format","{{.ID}}").splitlines())!=set(ids):
                raise ValueError("project membership changed")
            if count<2:
                raise ValueError("insufficient samples")
            status="DIAGNOSTIC_CAPTURED"
        finally:
            emit({"type":"status","status":status,"samples":count,"ranked_ready":False})
    return status


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project",required=True)
    p.add_argument("--services",required=True,help="comma-separated expected running service names")
    p.add_argument("--out",required=True)
    p.add_argument("--seconds",type=int,default=15)
    p.add_argument("--interval",type=int,default=2)
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    try:
        print(collect(a.project,a.services.split(","),a.out,a.seconds,a.interval,a.confirm_disposable))
        return 0
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
        print("Resource diagnostic incomplete; partial evidence retained if created.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
