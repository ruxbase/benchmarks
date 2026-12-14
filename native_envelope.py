#!/usr/bin/env python3
"""Hosted TrailBase process launch and read-only shared resource verification."""
import os
from pathlib import Path
import re
import subprocess
import time

import native_runtime
import platform_envelope as p
import resource_envelope as e
import resources

UNIT="rbbenchbudget-trailbase.service"
EXPECTED_PATH=e.CG/e.SLICE/UNIT


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def launch_args(args):
    require(os.getuid()>0 and os.getgid()>0,"ordinary runner account required")
    require(isinstance(args,list) and args and Path(args[0]).is_absolute(),"absolute native executable required")
    # Only the service manager invocation uses sudo; the target process uses
    # the current unprivileged account, with no extra capabilities.
    return ["sudo","-n","systemd-run","--quiet","--wait","--pipe",
            "--unit="+UNIT,"--slice="+e.SLICE,"--uid="+str(os.getuid()),
            "--gid="+str(os.getgid()),"--property=Type=exec",
            "--property=RuntimeMaxSec=895","--property=KillMode=control-group",
            "--property=NoNewPrivileges=yes","--working-directory="+str(Path.cwd()),"--",*args]


def systemctl(*args):
    out=subprocess.run(["systemctl",*args],stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                       text=True,check=True,timeout=10)
    return out.stdout.strip()


def unit_pid():
    raw=systemctl("show",UNIT,"--property=MainPID","--value")
    require(re.fullmatch(r"[0-9]+",raw) is not None,"invalid native unit PID")
    return int(raw)


def checked_path(pid,path):
    require(type(pid) is int and pid>1 and path==EXPECTED_PATH,"native process outside expected service")
    return path


def outside_harness():
    caller=e.path_for(os.getpid())
    require(caller!=e.CG/e.SLICE and e.CG/e.SLICE not in caller.parents,
            "workload harness inside SUT envelope")


class HostedServer:
    """Keep systemd-run wrapper and actual service PID distinct."""
    def __init__(self,args,log):
        require(p.enabled(),"explicit hosted native envelope required")
        outside_harness()
        require(os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted","hosted runner required")
        require(systemctl("show",UNIT,"--property=LoadState","--value")=="not-found",
                "native unit already exists")
        self.wrapper=subprocess.Popen(launch_args(args),stdout=log,stderr=log,stdin=subprocess.DEVNULL)
        self.pid=None
        try:
            deadline=time.monotonic()+15
            while time.monotonic()<deadline:
                require(self.wrapper.poll() is None,"native service launch failed")
                candidate=unit_pid()
                if candidate>1:
                    checked_path(candidate,e.path_for(candidate))
                    self.pid=candidate
                    break
                time.sleep(.1)
            require(self.pid is not None,"native unit start deadline")
        except BaseException:
            self.stop()
            raise

    @property
    def returncode(self):
        return self.wrapper.returncode

    def poll(self):
        return self.wrapper.poll()

    def stop(self):
        # Kill only the fixed disposable service; never signal a reused PID.
        subprocess.run(["sudo","-n","systemctl","stop",UNIT],stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL,check=True,timeout=20)
        try:
            self.wrapper.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.wrapper.kill()
            self.wrapper.wait(timeout=5)
        require(unit_pid()==0,"native service did not stop")


def capture(pid,identity):
    require(p.enabled(),"explicit hosted native envelope required")
    return _capture(pid,identity,p.PROFILE)


def _capture(pid,identity,profile):
    """Shared read-only implementation; callers enforce their execution guard."""
    outside_harness()
    require(any(" - cgroup2 " in row and row.split()[3:5]==["/",str(e.CG)]
                for row in Path("/proc/self/mountinfo").read_text().splitlines()),"full cgroup v2 hierarchy required")
    require(identity["status"]=="REVIEW_REQUIRED" and identity["ranked_ready"] is False
            and identity["archive_binary_match"] is True and identity["stable_snapshot"] is True
            and identity["pid"]==pid,"unverified native executable identity")
    proc=Path("/proc")/str(pid)
    deadline=time.monotonic()+30
    def members():
        require(unit_pid()==pid,"native unit PID changed")
        require(not resources.docker(deadline,"ps","-aq").strip(),"unexpected Docker container")
        native_runtime.own_process(proc)
        birth=native_runtime.generation(proc)
        require(birth==identity["process_start_ticks"],"native executable generation changed")
        path=checked_path(pid,e.path_for(pid))
        return {"trailbase":(pid,path)}
    first=members()
    snapshot=e.verify_tree(e.CG,first,profile["cpu_cores"],profile["memory_bytes"])
    require(members()==first,"native membership changed")
    second=e.verify_tree(e.CG,first,profile["cpu_cores"],profile["memory_bytes"])
    require({k:v for k,v in snapshot.items() if k!="process_count"}==
            {k:v for k,v in second.items() if k!="process_count"},"native envelope changed")
    return {**second,"kind":"ACTUAL_NATIVE_SHARED_ENVELOPE","status":p.STATUS,"platform":"trailbase",
            "profile":profile,"services":{"trailbase":{"pid":pid,"start_ticks":identity["process_start_ticks"],
                "binary_sha256":identity["binary_sha256"]}},"stable_snapshot":True,
            "workload_harness_outside_envelope":True,"competitive_profile_verified":False,
            "host_exclusivity":"NOT_ESTABLISHED","generator_admission":"NOT_ESTABLISHED"}
