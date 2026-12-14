"""Hosted whole-stack cgroup-v2 telemetry aligned to nominal k6 windows.

Parent counters include all verified service subtrees, not the local generator.
No comparative admission, no RSS or continuous peak claim.
"""
import hashlib
import functools
import inspect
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
WORKFLOW_OUT=None
FIELDS=("wall_ms","monotonic_ns","cpu_usage_usec","memory_bytes","swap_bytes","oom","oom_kill")
IO_KEYS=("rbytes","wbytes","rios","wios")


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


def parse_io_stat(raw):
    """Per-device charged block I/O; no device names, mount paths or network."""
    result={}
    for line in raw.splitlines():
        if not line.strip(): continue
        parts=line.split()
        device=parts[0]
        need(re.fullmatch(r"[0-9]+:[0-9]+",device) and device not in result and len(result)<256,
             "invalid block device inventory")
        fields={}
        for item in parts[1:]:
            pair=item.split("=")
            need(len(pair)==2 and pair[0] not in fields and re.fullmatch(r"[0-9]+",pair[1]),
                 "invalid io.stat field")
            fields[pair[0]]=int(pair[1])
        need(set(IO_KEYS)<=set(fields),"missing block I/O counters")
        result[device]={k:fields[k] for k in IO_KEYS}
    return result or None


def sample_shape(row):
    return (set(row) in (set(FIELDS),set(FIELDS)|{"io_devices"})
            and all(type(row[k]) is int and row[k]>=0 for k in FIELDS) and row["swap_bytes"]==0)


def io_summary(rows):
    """No assumed zero for absent/changed device inventory."""
    devices=[row.get("io_devices") for row in rows]
    for d in devices:
        if d is None: continue
        need(isinstance(d,dict) and 0<len(d)<=256,"invalid I/O inventory")
        for key,c in d.items():
            need(re.fullmatch(r"[0-9]+:[0-9]+",key) and isinstance(c,dict) and set(c)==set(IO_KEYS)
                 and all(type(v) is int and v>=0 for v in c.values()),"invalid I/O counters")
    for left,right in zip(devices,devices[1:]):
        if left is not None and right is not None:
            for device in set(left)&set(right):
                need(all(right[device][k]>=left[device][k] for k in IO_KEYS),"block I/O counter reset")
    if any(d is None for d in devices) or any(set(d)!=set(devices[0]) for d in devices):
        return {"status":"NOT_MEASURED","reason":"EMPTY_MISSING_OR_CHANGED_DEVICE_INVENTORY"}
    delta={k:sum(devices[-1][d][k]-devices[0][d][k] for d in devices[0]) for k in IO_KEYS}
    return {"status":"OBSERVED_REVIEW_REQUIRED","read_bytes":delta["rbytes"],"write_bytes":delta["wbytes"],
            "read_operations":delta["rios"],"write_operations":delta["wios"],"device_count":len(devices[0]),
            "definition":"cgroup io.stat charged block-layer counters; cache hits excluded; stacked device double accounting not ruled out"}


def summarize(samples,window,*,margin_ms=0):
    start,end=window["start_unix_ms"],window["end_unix_ms"]
    feature=window["kind"]=="remote_feature_workflow_window"
    need((feature or window["kind"]=="k6_nominal_arrival_window") and type(start) is int and type(end) is int
         and (3000<=end-start<=90000 if feature else 10000<=end-start<=45000),"invalid measurement window")
    need(type(margin_ms) is int and 0<=margin_ms<=100,"invalid clock margin")
    need(2<=len(samples)<=(160 if feature else 120),"invalid sample count")
    chosen=[]
    for row in samples:
        need(sample_shape(row),"invalid cgroup sample")
    for a,b in zip(samples,samples[1:]):
        dt=(b["monotonic_ns"]-a["monotonic_ns"])/1e9
        wall=(b["wall_ms"]-a["wall_ms"])/1000
        need(0<dt<=2.5 and abs(dt-wall)<=.25 and wall>0,"sample gap or clock discontinuity")
        need(b["cpu_usage_usec"]>=a["cpu_usage_usec"] and b["oom"]==a["oom"] and b["oom_kill"]==a["oom_kill"],
             "counter reset or OOM observed")
        if start+margin_ms<=a["wall_ms"] and b["wall_ms"]<=end-margin_ms:
            chosen.append((a,b,dt))
    covered=sum(dt for _,_,dt in chosen)
    need(len(chosen)>=2 and covered>=.7*(end-start)/1000,"insufficient in-window coverage")
    cpu=sum(b["cpu_usage_usec"]-a["cpu_usage_usec"] for a,b,_ in chosen)
    memory=[chosen[0][0]["memory_bytes"]]+[b["memory_bytes"] for _,b,_ in chosen]
    io_summary(samples)  # validate resets across the complete capture
    disk=io_summary([chosen[0][0]]+[b for _,b,_ in chosen])
    return {"status":"ALIGNED_NATIVE_CAPTURED_REVIEW_REQUIRED","ranked_ready":False,
            "measurement_window":window,"intervals_in_window":len(chosen),"covered_seconds":covered,
            "samples_total":len(samples),"cpu_mean_cores":cpu/1e6/covered,
            "cpu_interval_max_cores":max((b["cpu_usage_usec"]-a["cpu_usage_usec"])/1e6/dt for a,b,dt in chosen),
            "memory_sample_mean_bytes":statistics.mean(memory),"memory_sample_max_bytes":max(memory),
            "memory_definition":"cgroup memory.current including charged cache; sampled, not RSS or continuous peak",
            "disk_io":disk,"network_io":{"status":"NOT_MEASURED","reason":"NO_VERIFIED_PER_ENVELOPE_NETWORK_ACCOUNTING"},
            "generator_admission":"NOT_ESTABLISHED"}


def bind(receipt,workflow_out=None):
    global BOUND,WORKFLOW_OUT
    need(p.enabled(),"explicit hosted envelope required")
    platform=receipt["platform"]
    expected={"trailbase"} if platform=="trailbase" else p.expected_services(platform)
    need(receipt["status"]==p.STATUS and receipt["ranked_ready"] is False and receipt["stable_snapshot"] is True
         and receipt["profile"]==p.PROFILE and set(receipt["services"])==expected,"unverified envelope binding")
    need(BOUND is None,"duplicate envelope binding")
    if workflow_out is not None:
        WORKFLOW_OUT=Path(workflow_out)
        WORKFLOW_OUT.mkdir(mode=0o700,exist_ok=False)
    BOUND=receipt


def for_trial(platform):
    if not p.enabled(): return None
    need(BOUND is not None and BOUND["platform"]==platform,"missing exact envelope binding")
    return Sampler(BOUND)


class Sampler:
    def __init__(self,receipt):
        self.receipt=receipt
        self.profile=receipt["profile"]
        self.root=e.CG/e.SLICE
        self.paths={}
        self.samples=[]
        self.done=threading.Event()
        self.thread=None
        self.error=None
        self.inode=None
        self.sample_cap=120

    def verify(self):
        stat=self.root.stat()
        need((stat.st_dev,stat.st_ino)==self.inode,"envelope replaced")
        for name,row in self.receipt["services"].items():
            pid=row["pid"]
            need(native_runtime.generation(Path("/proc")/str(pid))==row["start_ticks"],"service generation changed")
            path=e.path_for(pid)
            need(self.paths[name]==(pid,path),"service cgroup changed")
        e.verify_tree(e.CG,self.paths,self.profile["cpu_cores"],self.profile["memory_bytes"])

    def sample(self):
        self.verify()
        start=time.monotonic_ns()
        wall=time.time_ns()//1000000
        cpu=counters((self.root/"cpu.stat").read_text(),("usage_usec",))
        events=counters((self.root/"memory.events").read_text(),("oom","oom_kill"))
        memory=int((self.root/"memory.current").read_text())
        swap=int((self.root/"memory.swap.current").read_text())
        try:
            io=parse_io_stat((self.root/"io.stat").read_text())
        except (FileNotFoundError,PermissionError):
            io=None
        need(time.monotonic_ns()-start<=250000000,"sample read too slow")
        self.samples.append(dict(wall_ms=wall,monotonic_ns=start,cpu_usage_usec=cpu["usage_usec"],
                                 memory_bytes=memory,swap_bytes=swap,io_devices=io,**events))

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
                need(len(self.samples)<self.sample_cap-1,"sample cap exceeded")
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


    def finish_workflow(self,begin,end,path,scenario,workload_status):
        # After stopping the polling thread, take an explicit final boundary
        # snapshot, even for workflows shorter than the polling interval.
        if self.error is None:
            try:
                self.sample()
            except (ValueError,OSError,KeyError,TypeError) as exc:
                self.error=type(exc).__name__
        raw={"kind":"WORKFLOW_NATIVE_RAW","ranked_ready":False,
             "platform":self.receipt["platform"],"scenario":scenario,
             "workload_status":workload_status,"envelope":self.receipt,
             "workload_begin_monotonic_ns":begin,"workload_end_monotonic_ns":end,
             "samples":self.samples,"error_class":self.error}
        with Path(path).open("x") as f:
            json.dump(raw,f,sort_keys=True,allow_nan=False)
        need(self.error is None,"incomplete workflow resource collection")
        result=summarize_workflow(self.samples,begin,end)
        result.update(platform=self.receipt["platform"],scenario=scenario,
                      workload_status=workload_status,service_count=len(self.paths),
                      profile=self.receipt["profile"],evidence_file=Path(path).name,
                      evidence_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest())
        return result


def summarize_workflow(samples,begin,end):
    """Boundary accounting, not k6 timing; includes driver and verification overhead."""
    need(2<=len(samples)<=200,"invalid workflow sample count")
    for row in samples:
        need(sample_shape(row),"invalid workflow cgroup sample")
    first,last=samples[0],samples[-1]
    need(type(begin) is int and type(end) is int
         and first["monotonic_ns"]<=begin<end<=last["monotonic_ns"],"unbracketed workload")
    rates=[]
    for a,b in zip(samples,samples[1:]):
        dt=(b["monotonic_ns"]-a["monotonic_ns"])/1e9
        wall=(b["wall_ms"]-a["wall_ms"])/1000
        need(0<dt<=2.5 and wall>=0 and abs(dt-wall)<=.25,"workflow sample gap or clock discontinuity")
        need(b["cpu_usage_usec"]>=a["cpu_usage_usec"] and b["oom"]==a["oom"] and b["oom_kill"]==a["oom_kill"],
             "workflow counter reset or OOM")
        rates.append((b["cpu_usage_usec"]-a["cpu_usage_usec"])/1e6/dt)
    seconds=(last["monotonic_ns"]-first["monotonic_ns"])/1e9
    actual=(end-begin)/1e9
    need(seconds<=185 and seconds-actual<=2.5,"excessive workflow boundary overhead")
    cpu=last["cpu_usage_usec"]-first["cpu_usage_usec"]
    memory=[r["memory_bytes"] for r in samples]
    return {"status":"WORKFLOW_RESOURCES_CAPTURED_REVIEW_REQUIRED","ranked_ready":False,
            "scope":"whole diagnostic workflow, including setup/denials/verification/restoration; boundary overhead retained",
            "workload_elapsed_seconds":actual,"boundary_elapsed_seconds":seconds,
            "boundary_overhead_seconds":seconds-actual,"samples_total":len(samples),
            "cpu_total_usec":cpu,"cpu_mean_cores":cpu/1e6/seconds,"cpu_interval_max_cores":max(rates),
            "memory_sample_mean_bytes":statistics.mean(memory),"memory_sample_max_bytes":max(memory),
            "memory_definition":"cgroup memory.current including charged cache; sampled, not RSS or continuous peak",
            "disk_io":io_summary(samples),"network_io":{"status":"NOT_MEASURED","reason":"NO_VERIFIED_PER_ENVELOPE_NETWORK_ACCOUNTING"},
            "generator_admission":"NOT_ESTABLISHED",
            "cross_workload_comparable":False}


def workflow(scenario):
    need(scenario in ("B01","B04","B05","B08"),"unsupported workflow")
    def decorate(func):
        signature=inspect.signature(func)
        @functools.wraps(func)
        def wrapped(*args,**kwargs):
            bound=signature.bind(*args,**kwargs)
            evidence=bound.arguments["evidence"]
            sampler=for_trial(bound.arguments["platform"])
            if sampler is None:
                return func(*args,**kwargs)
            need(WORKFLOW_OUT is not None,"missing workflow evidence directory")
            path=WORKFLOW_OUT/f"resource-trial-{scenario}.json"
            need(not path.exists(),"workflow evidence already exists")
            sampler.sample_cap=200
            sampler.start()
            begin=time.monotonic_ns()
            success=False
            try:
                result=func(*args,**kwargs)
                need(evidence.get("status")=="DIAGNOSTIC_PASS","workflow diagnostic incomplete")
                success=True
                return result
            finally:
                end=time.monotonic_ns()
                if not success:
                    evidence["status"]="INCOMPLETE"
                try:
                    sampler.stop()
                    evidence["workflow_resources"]=sampler.finish_workflow(
                        begin,end,path,scenario,"DIAGNOSTIC_PASS" if success else "INCOMPLETE")
                except (ValueError,OSError,KeyError,TypeError) as exc:
                    evidence["status"]="INCOMPLETE"
                    evidence["workflow_resources"]={"status":"INCOMPLETE","ranked_ready":False,
                                                     "scenario":scenario,"failure_class":type(exc).__name__}
                    if success:
                        raise
        return wrapped
    return decorate
