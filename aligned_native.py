"""Hosted whole-stack cgroup-v2 telemetry aligned to nominal k6 windows.

Parent counters include all verified service subtrees, not the local generator.
No comparative admission, no RSS or continuous peak claim.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import threading
import time

import native_runtime
import platform_envelope as p
import resource_envelope as e

BOUND=None
FIELDS=("wall_ms","monotonic_ns","cpu_usage_usec","memory_bytes","swap_bytes","oom","oom_kill")


def need(ok,msg):
    if not ok: raise ValueError(msg)


def counters(raw,keys):
    data={}
    for line in raw.splitlines():
        parts=line.split()
        need(len(parts)==2 and re.fullmatch(r"[0-9]+",parts[1]) and parts[0] not in data,"invalid counter file")
        data[parts[0]]=int(parts[1])
    need(set(keys)<=set(data),"missing counter")
    return {k:data[k] for k in keys}


def summarize(samples,window):
    start,end=window["start_unix_ms"],window["end_unix_ms"]
    need(window["kind"]=="k6_nominal_arrival_window" and type(start) is int and type(end) is int
         and 10000<=end-start<=45000,"invalid nominal window")
    need(2<=len(samples)<=120,"invalid sample count")
    chosen=[]
    for row in samples:
        need(set(row)==set(FIELDS) and all(type(row[k]) is int and row[k]>=0 for k in FIELDS)
             and row["swap_bytes"]==0,"invalid cgroup sample")
    for a,b in zip(samples,samples[1:]):
        dt=(b["monotonic_ns"]-a["monotonic_ns"])/1e9
        wall=(b["wall_ms"]-a["wall_ms"])/1000
        need(0<dt<=2.5 and abs(dt-wall)<=.25 and wall>0,"sample gap or clock discontinuity")
        need(b["cpu_usage_usec"]>=a["cpu_usage_usec"] and b["oom"]==a["oom"] and b["oom_kill"]==a["oom_kill"],
             "counter reset or OOM observed")
        if start<=a["wall_ms"] and b["wall_ms"]<=end:
            chosen.append((a,b,dt))
    covered=sum(dt for _,_,dt in chosen)
    need(len(chosen)>=2 and covered>=.7*(end-start)/1000,"insufficient in-window coverage")
    cpu=sum(b["cpu_usage_usec"]-a["cpu_usage_usec"] for a,b,_ in chosen)
    memory=[chosen[0][0]["memory_bytes"]]+[b["memory_bytes"] for _,b,_ in chosen]
    return {"status":"ALIGNED_NATIVE_CAPTURED_REVIEW_REQUIRED","ranked_ready":False,
            "measurement_window":window,"intervals_in_window":len(chosen),"covered_seconds":covered,
            "samples_total":len(samples),"cpu_mean_cores":cpu/1e6/covered,
            "cpu_interval_max_cores":max((b["cpu_usage_usec"]-a["cpu_usage_usec"])/1e6/dt for a,b,dt in chosen),
            "memory_sample_mean_bytes":statistics.mean(memory),"memory_sample_max_bytes":max(memory),
            "memory_definition":"cgroup memory.current including charged cache; sampled, not RSS or continuous peak",
            "disk_network":"NOT_MEASURED","generator_admission":"NOT_ESTABLISHED"}


def bind(receipt):
    global BOUND
    need(p.enabled(),"explicit hosted envelope required")
    platform=receipt["platform"]
    expected={"trailbase"} if platform=="trailbase" else p.expected_services(platform)
    need(receipt["status"]==p.STATUS and receipt["ranked_ready"] is False and receipt["stable_snapshot"] is True
         and receipt["profile"]==p.PROFILE and set(receipt["services"])==expected,"unverified envelope binding")
    need(BOUND is None,"duplicate envelope binding")
    BOUND=receipt


def for_trial(platform):
    if not p.enabled(): return None
    need(BOUND is not None and BOUND["platform"]==platform,"missing exact envelope binding")
    return Sampler(BOUND)


class Sampler:
    def __init__(self,receipt):
        self.receipt=receipt
        self.root=e.CG/e.SLICE
        self.paths={}
        self.samples=[]
        self.done=threading.Event()
        self.thread=None
        self.error=None
        self.inode=None

    def verify(self):
        stat=self.root.stat()
        need((stat.st_dev,stat.st_ino)==self.inode,"envelope replaced")
        for name,row in self.receipt["services"].items():
            pid=row["pid"]
            need(native_runtime.generation(Path("/proc")/str(pid))==row["start_ticks"],"service generation changed")
            path=e.path_for(pid)
            need(self.paths[name]==(pid,path),"service cgroup changed")
        e.verify_tree(e.CG,self.paths,p.PROFILE["cpu_cores"],p.PROFILE["memory_bytes"])

    def sample(self):
        self.verify()
        start=time.monotonic_ns()
        wall=time.time_ns()//1000000
        cpu=counters((self.root/"cpu.stat").read_text(),("usage_usec",))
        events=counters((self.root/"memory.events").read_text(),("oom","oom_kill"))
        memory=int((self.root/"memory.current").read_text())
        swap=int((self.root/"memory.swap.current").read_text())
        need(time.monotonic_ns()-start<=250000000,"sample read too slow")
        self.samples.append(dict(wall_ms=wall,monotonic_ns=start,cpu_usage_usec=cpu["usage_usec"],
                                 memory_bytes=memory,swap_bytes=swap,**events))

    def start(self):
        stat=self.root.stat()
        self.inode=(stat.st_dev,stat.st_ino)
        self.paths={k:(v["pid"],e.path_for(v["pid"])) for k,v in self.receipt["services"].items()}
        self.sample()
        self.thread=threading.Thread(target=self.loop,daemon=True)
        self.thread.start()

    def loop(self):
        try:
            while not self.done.wait(1):
                need(len(self.samples)<119,"sample cap exceeded")
                self.sample()
        except (ValueError,OSError,KeyError,TypeError) as exc:
            self.error=type(exc).__name__

    def stop(self):
        self.done.set()
        if self.thread is not None:
            self.thread.join(5)
            if self.thread.is_alive(): self.error="SAMPLER_TIMEOUT"
        if self.error is None:
            try: self.verify()
            except (ValueError,OSError,KeyError,TypeError) as exc: self.error=type(exc).__name__

    def finish(self,window,path,plan_sha256):
        raw={"kind":"ALIGNED_NATIVE_RAW","ranked_ready":False,"platform":self.receipt["platform"],
             "envelope":self.receipt,"samples":self.samples,"measurement_window":window,
             "plan_sha256":plan_sha256,"error_class":self.error}
        with Path(path).open("x") as f:
            json.dump(raw,f,sort_keys=True,allow_nan=False)
        need(self.error is None,"incomplete cgroup collection")
        result=summarize(self.samples,window)
        result.update(evidence_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                      evidence_file=Path(path).name,plan_sha256=plan_sha256,
                      platform=self.receipt["platform"],service_count=len(self.paths),
                      profile=self.receipt["profile"])
        return result
