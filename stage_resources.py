"""Local Docker diagnostics aligned to the k6 nominal arrival window.

Samples spanning setup/teardown are retained raw but excluded from summaries.
No claim of continuous CPU coverage, peak RSS, or host exclusivity.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import threading
import time
from urllib.parse import urlsplit

import resources
import read_bench


def validate_config(project,services,origin):
    if not isinstance(project,str) or not re.fullmatch(r"rbbench-[a-z0-9][a-z0-9_-]{1,54}",project):
        raise ValueError("disposable rbbench project required")
    if not isinstance(services,list) or not services or len(set(services))!=len(services) or any(not re.fullmatch(r"[A-Za-z0-9_.-]+",s) for s in services):
        raise ValueError("explicit unique service inventory required")
    read_bench.target_origin(origin)
    if urlsplit(origin).hostname!="127.0.0.1":
        raise ValueError("resource alignment requires IPv4 loopback")


def membership(project,deadline):
    return set(resources.docker(deadline,"ps","-a","--no-trunc","--filter",
                                "label=com.docker.compose.project="+project,"--format","{{.ID}}").splitlines())


def port_binding(ids,origin,deadline):
    wanted=str(urlsplit(origin).port)
    matches=0
    for cid in ids:
        ports=json.loads(resources.docker(deadline,"inspect","--format","{{json .NetworkSettings.Ports}}",cid))
        for bindings in (ports or {}).values():
            for binding in bindings or []:
                if binding.get("HostIp") not in ("127.0.0.1","::1"):
                    raise ValueError("non-loopback published port")
                if binding.get("HostIp")=="127.0.0.1" and binding.get("HostPort")==wanted:
                    matches+=1
    if matches!=1:
        raise ValueError("origin port not uniquely bound by sampled project")


def summarize_samples(samples,window):
    start,end=window["start_unix_ms"],window["end_unix_ms"]
    if window.get("kind")!="k6_nominal_arrival_window" or type(start) is not int or type(end) is not int or not 10000<=end-start<=45000:
        raise ValueError("invalid measurement window")
    selected=[]
    prior=None
    for row in samples:
        a,b=row["start_unix_ms"],row["end_unix_ms"]
        if type(a) is not int or type(b) is not int or not a<=b or prior is not None and a<prior:
            raise ValueError("invalid sample chronology")
        prior=b
        if abs((b-a)-row["elapsed_ms"])>250:
            raise ValueError("wall clock discontinuity")
        for key in ("stack_cpu_percent","stack_memory_bytes"):
            if type(row[key]) not in (int,float) or not math.isfinite(row[key]) or row[key]<0:
                raise ValueError("invalid resource sample")
        if start<=a and b<=end:
            selected.append(row)
    if len(selected)<2:
        raise ValueError("insufficient in-window resource samples")
    def metric(key):
        values=[x[key] for x in selected]
        return {"sample_mean":statistics.mean(values),"sample_max":max(values),"sample_min":min(values)}
    return {"measurement_window":window,"samples_total":len(samples),"samples_in_window":len(selected),
            "samples_excluded":len(samples)-len(selected),"cpu_percent":metric("stack_cpu_percent"),
            "memory_bytes":metric("stack_memory_bytes"),"ranked_ready":False}


class Sampler:
    def __init__(self,project,services,origin,output,deadline):
        validate_config(project,services,origin)
        self.project,self.services,self.origin=project,services,origin
        self.path=Path(output)
        self.deadline=deadline
        self.done=threading.Event()
        self.thread=None
        self.error=None
        self.samples=[]
        self.ids={}
        self.complete=False

    def emit(self,row):
        with self.path.open("a",encoding="utf-8") as f:
            f.write(json.dumps(row,sort_keys=True,allow_nan=False)+"\n")

    def start(self):
        with os.fdopen(os.open(self.path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
            f.write(json.dumps({"type":"status","status":"INCOMPLETE","ranked_ready":False})+"\n")
        try:
            self.ids=resources.identify(self.project,min(self.deadline,time.monotonic()+20))
            if sorted(x["service"] for x in self.ids.values())!=sorted(self.services):
                raise ValueError("runtime membership differs from declared inventory")
            port_binding(self.ids,self.origin,self.deadline)
            self.emit({"type":"inventory","project":self.project,"containers":self.ids,"ranked_ready":False})
            self.thread=threading.Thread(target=self.loop,daemon=True)
            self.thread.start()
        except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as e:
            self.error=type(e).__name__
            raise

    def loop(self):
        try:
            while not self.done.is_set() and time.monotonic()+1<self.deadline:
                if membership(self.project,self.deadline)!=set(self.ids):
                    raise ValueError("project membership changed")
                start=time.time_ns()//1000000
                mono=time.monotonic()
                raw=resources.docker(self.deadline,"stats","--no-stream","--no-trunc","--format","{{json .}}",*sorted(self.ids))
                end=time.time_ns()//1000000
                stats=resources.parse_stats(raw,self.ids)
                sample={"type":"sample","start_unix_ms":start,"end_unix_ms":end,
                        "elapsed_ms":round((time.monotonic()-mono)*1000),
                        "containers":stats,"stack_cpu_percent":sum(x["cpu_percent"] for x in stats.values()),
                        "stack_memory_bytes":sum(x["memory_bytes"] for x in stats.values())}
                self.samples.append(sample)
                self.emit(sample)
                self.done.wait(2)
        except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as e:
            self.error=type(e).__name__

    def stop(self):
        self.done.set()
        if self.thread is not None:
            self.thread.join(timeout=11)
            if self.thread.is_alive():
                self.error="SAMPLER_TIMEOUT"
        if self.thread is not None and self.error is None:
            try:
                if resources.identify(self.project,min(self.deadline,time.monotonic()+10))!=self.ids:
                    raise ValueError("runtime inventory changed")
                self.complete=True
            except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as e:
                self.error=type(e).__name__
        if self.path.is_file():
            self.emit({"type":"status","status":"CAPTURED" if self.complete else "INCOMPLETE",
                       "samples":len(self.samples),"error_class":self.error,"ranked_ready":False})

    def summarize(self,window):
        if not self.complete or self.error:
            raise ValueError("incomplete resource collection")
        result=summarize_samples(self.samples,window)
        result["evidence_file"]=self.path.name
        result["evidence_sha256"]=hashlib.sha256(self.path.read_bytes()).hexdigest()
        result["project"]=self.project
        return result
