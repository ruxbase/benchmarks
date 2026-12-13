#!/usr/bin/env python3
"""Read-only pinned TrailBase process inventory (Linux cgroup v2, diagnostic)."""
import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import time
import zipfile

ARCHIVE_SHA256="90981051f6ec131932857ff905f1de3736692649119d9b9cc096cae21632362b"
CAP=30
MAX_BYTES=256*1024*1024


def require(ok,message):
    if not ok:
        raise ValueError(message)


def digest(stream,deadline):
    h=hashlib.sha256()
    size=0
    while True:
        require(time.monotonic()<deadline,"hash deadline exceeded")
        chunk=stream.read(1024*1024)
        if not chunk:
            break
        size+=len(chunk)
        require(size<=MAX_BYTES,"binary exceeds audit size limit")
        h.update(chunk)
    require(size>0,"empty binary")
    return h.hexdigest()


def archive_member(archive,deadline):
    with Path(archive).open("rb") as f:
        require(digest(f,deadline)==ARCHIVE_SHA256,"official archive checksum mismatch")
        f.seek(0)
        with zipfile.ZipFile(f) as z:
            entries=[x for x in z.infolist() if not x.is_dir() and PurePosixPath(x.filename).name=="trail"]
            require(len(entries)==1 and 0<entries[0].file_size<=MAX_BYTES,"ambiguous native binary")
            with z.open(entries[0]) as binary:
                return digest(binary,deadline)


def generation(proc):
    raw=(proc/"stat").read_text()
    # comm may contain spaces or parentheses; field 22 is starttime.
    tail=raw.rsplit(")",1)[1].split()
    require(len(tail)>=20 and tail[0]!="Z","invalid live process")
    value=int(tail[19])
    require(value>0,"invalid start time")
    return value


def own_process(proc):
    status=(proc/"status").read_text()
    uid=re.search(r"^Uid:\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*$",status,re.M)
    require(uid and all(int(v)==os.getuid() for v in uid.groups()),"process owner mismatch")


def parse_cpu(text):
    a,b=text.split()
    period=int(b)
    require(period>0,"invalid CPU period")
    if a=="max":
        return None
    quota=int(a)
    require(quota>0,"invalid CPU quota")
    return Decimal(quota)/period


def parse_memory(text):
    text=text.strip()
    if text=="max":
        return None
    value=int(text)
    require(value>0,"invalid memory limit")
    return value


def cgroup_limits(proc,root=Path("/sys/fs/cgroup"),mountinfo=None):
    root=Path(root)
    lines=(proc/"cgroup").read_text().splitlines()
    paths=[x[3:] for x in lines if x.startswith("0::")]
    require(len(paths)==1,"unified cgroup v2 required")
    rel=PurePosixPath(paths[0])
    require(rel.is_absolute() and ".." not in rel.parts,"invalid cgroup path")
    if mountinfo is None:
        mountinfo=Path("/proc/self/mountinfo").read_text()
    mounts=[line.split(" - ",1) for line in mountinfo.splitlines() if " - " in line]
    # Require full hierarchy visible; a delegated mount root could hide limits.
    matching=[a.split() for a,b in mounts if b.split()[0]=="cgroup2" and a.split()[4]==str(root)]
    require(len(matching)==1 and matching[0][3]=="/","full cgroup hierarchy not visible")
    leaf=root.joinpath(*rel.parts[1:])
    require(leaf.resolve(strict=True)==leaf and root.resolve(strict=True)==root,"invalid cgroup hierarchy")
    quotas=[]
    memories=[]
    current=leaf
    levels=0
    while True:
        levels+=1
        require(levels<=64,"cgroup hierarchy too deep")
        for name,parser,values in (("cpu.max",parse_cpu,quotas),("memory.max",parse_memory,memories)):
            path=current/name
            # A controller may be unavailable; record no observed finite limit.
            if path.is_file():
                value=parser(path.read_text().strip())
                if value is not None:
                    values.append(value)
        if current==root:
            break
        current=current.parent
    # Affinity includes the effective cpuset for this thread, not other threads.
    affinity=len(os.sched_getaffinity(int(proc.name)))
    require(affinity>0,"empty affinity")
    effective=min([Decimal(affinity),*quotas])
    return {"hierarchy_levels":levels,"affinity_cpus":affinity,
            "ancestor_cpu_quota_min":str(min(quotas).normalize()) if quotas else None,
            "observed_cpu_upper_bound":str(effective.normalize()),
            "ancestor_memory_max_min_bytes":min(memories) if memories else None,
            "dedicated_cgroup":"NOT_ESTABLISHED"}


def listening(proc,port):
    sockets=set()
    for fd in (proc/"fd").iterdir():
        try:
            target=os.readlink(fd)
        except FileNotFoundError:
            continue
        m=re.fullmatch(r"socket:\[(\d+)\]",target)
        if m:
            sockets.add(m[1])
    listeners=[]
    for name in ("tcp","tcp6"):
        path=proc/"net"/name
        if not path.is_file() and name=="tcp6":
            continue
        for line in path.read_text().splitlines()[1:]:
            fields=line.split()
            if len(fields)>9 and fields[3]=="0A" and fields[9] in sockets:
                address,number=fields[1].split(":")
                listeners.append((name,address,int(number,16)))
    require(listeners.count(("tcp","0100007F",port))==1,"expected loopback listener missing")
    require(all((kind=="tcp" and addr=="0100007F") or
                (kind=="tcp6" and addr=="00000000000000000000000001000000")
                for kind,addr,_ in listeners),"non-loopback native listener")
    return len(listeners)


def capture(pid,binary,archive,port,evidence,confirmed=False):
    require(confirmed and type(pid) is int and pid>1 and type(port) is int and 1024<=port<=65535,
            "explicit disposable process required")
    evidence.update(kind="TRAILBASE_NATIVE_RUNTIME_INVENTORY",release="v0.37.5",status="INCOMPLETE",
                    ranked_ready=False,cap_seconds=CAP,archive_sha256=ARCHIVE_SHA256,
                    host_exclusivity="NOT_ESTABLISHED",topology_equivalence="NOT_ESTABLISHED",
                    generator_admission="NOT_ESTABLISHED")
    started=time.monotonic()
    deadline=started+CAP
    proc=Path("/proc")/str(pid)
    issues=[]
    try:
        own_process(proc)
        birth=generation(proc)
        path=Path(binary).resolve(strict=True)
        require(stat.S_ISREG(path.stat().st_mode),"regular executable required")
        exe=proc/"exe"
        require(os.path.samefile(path,exe),"running executable differs from requested binary")
        expected=archive_member(archive,deadline)
        with exe.open("rb") as f:
            observed=digest(f,deadline)
        require(observed==expected,"running binary differs from official archive")
        evidence.update(binary_sha256=observed,archive_binary_match=True,pid=pid,process_start_ticks=birth)
        before=listening(proc,port)
        evidence["loopback_listener_verified"]=True
        evidence["owned_tcp_listeners"]=before
        try:
            limits=cgroup_limits(proc)
            evidence["cgroup_v2"]=limits
            if limits["ancestor_cpu_quota_min"] is None:
                issues.append("FINITE_CPU_QUOTA_NOT_OBSERVED")
            if limits["ancestor_memory_max_min_bytes"] is None:
                issues.append("FINITE_MEMORY_LIMIT_NOT_OBSERVED")
            require(cgroup_limits(proc)==limits,"cgroup limits changed")
        except (ValueError,OSError,ArithmeticError):
            issues.append("CGROUP_LIMITS_UNVERIFIED")
            evidence.pop("cgroup_v2",None)
        own_process(proc)
        require(generation(proc)==birth and os.path.samefile(path,exe) and listening(proc,port)==before,
                "process generation or listener changed")
        evidence["stable_snapshot"]=True
        issues.extend(["DEDICATED_PROCESS_GROUP_REVIEW_REQUIRED","INDEPENDENT_RESOURCE_LOCK_REVIEW_REQUIRED"])
        evidence["status"]="REVIEW_REQUIRED"
    except (ValueError,OSError,KeyError,TypeError,ArithmeticError,zipfile.BadZipFile) as exc:
        evidence["failure_class"]=type(exc).__name__
    finally:
        evidence["issues"]=issues
        evidence["elapsed_seconds"]=time.monotonic()-started
        if evidence["elapsed_seconds"]>CAP:
            evidence["status"]="INCOMPLETE"
    return evidence


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pid",type=int,required=True)
    p.add_argument("--binary",required=True)
    p.add_argument("--archive",required=True)
    p.add_argument("--port",type=int,required=True)
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    try:
        r=capture(a.pid,a.binary,a.archive,a.port,{},a.confirm_disposable)
        print(json.dumps(r,indent=2,allow_nan=False))
        return 1 if r["status"]=="REVIEW_REQUIRED" else 2
    except (ValueError,OSError,TypeError):
        print("Native inventory unavailable; no admission claim.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
