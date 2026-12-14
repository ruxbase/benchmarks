#!/usr/bin/env python3
"""Bounded synthetic private-link and generator diagnostic; never ranked admission."""
import argparse
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time

import host_admission as h

ROOT=Path(__file__).resolve().parent
CONFIG=ROOT/"configs/link-admission.json"
PRIVATE=[ipaddress.ip_network(x) for x in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
PORT=18491
BODY=b"r"*1024


def require(ok,msg):
    if not ok: raise ValueError(msg)


def config():
    value=json.loads(CONFIG.read_text())
    require(value["schema"]==1 and value["ranked_ready"] is False and
            value["status"]=="PROPOSED_OWNER_REVIEW_REQUIRED" and
            value["capacity_rates"]==[100,1000,5000] and value["hosted_rates"]==[100,500] and
            value["seconds_per_stage"]==10 and value["port"]==PORT and value["payload_bytes"]==len(BODY),
            "invalid link profile")
    return value


def profile_hash():
    return hashlib.sha256(CONFIG.read_bytes()).hexdigest()


def private_ip(value):
    ip=ipaddress.IPv4Address(value)
    require(any(ip in n for n in PRIVATE),"explicit RFC1918 address required")
    return str(ip)


def addresses(local,peer,hosted=False):
    if hosted:
        require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
                and local==peer=="127.0.0.1","hosted loopback only")
        return local,peer
    local,peer=private_ip(local),private_ip(peer)
    require(local!=peer,"distinct private endpoints required")
    return local,peer


def validate_route(rows,local,peer):
    require(isinstance(rows,list) and len(rows)==1,"ambiguous route")
    row=rows[0]
    require(row.get("dst")==peer and row.get("dev") not in (None,"","lo")
            and row.get("prefsrc",row.get("src"))==local and row.get("type","unicast")=="unicast",
            "private source route mismatch")
    if "gateway" in row: private_ip(row["gateway"])


def route(local,peer,hosted):
    if not hosted:
        validate_route(json.loads(h.command(["ip","-j","route","get",peer])),local,peer)


def secret(path):
    path=Path(path)
    info=path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and
            stat.S_IMODE(info.st_mode)==0o600 and info.st_nlink==1,"private key file required")
    raw=path.read_text().strip()
    require(re.fullmatch(r"[a-f0-9]{64}",raw),"invalid ephemeral link key")
    return raw


def receipt(path):
    with Path(path).open("rb") as f: raw=f.read(65537)
    require(len(raw)<=65536,"oversized host receipt")
    return json.loads(raw),hashlib.sha256(raw).hexdigest()


def session_identity(sut,generator,sh,gh):
    pair=h.pair(sut,generator)
    return {"execution":"OPERATOR_PRIVATE_LINK","host_pair_verified":True,
            "source_commit":pair["source_commit"],"source_tree":pair["source_tree"],
            "host_receipt_sha256":{"sut":sh,"generator":gh},"nonce":sut["nonce"]}


def bind_session(args,role):
    if args.hosted:
        return {"execution":"HOSTED_LOOPBACK_ONLY","host_pair_verified":False}
    sut,sh=receipt(args.sut)
    generator,gh=receipt(args.generator)
    pair=session_identity(sut,generator,sh,gh)
    own=sut if role=="sut" else generator
    nonce=own["nonce"]
    require(h.fingerprint("machine",nonce,Path("/etc/machine-id").read_text().strip())==own["machine_fingerprint"]
            and h.fingerprint("boot",nonce,Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-",""))
            ==own["boot_fingerprint"],"current host differs from preflight")
    require(h.command(["git","rev-parse","HEAD"])==pair["source_commit"] and
            h.command(["git","rev-parse","HEAD^{tree}"])==pair["source_tree"] and
            not h.command(["git","status","--porcelain","--untracked-files=all"]),"checkout differs from preflight")
    return pair


def probe_p95(values):
    require(len(values)==config()["probe_count"] and
            all(type(v) in (int,float) and math.isfinite(v) and v>=0 for v in values),"invalid link samples")
    p95=sorted(values)[math.ceil(.95*len(values))-1]
    require(p95<=config()["probe_p95_ms"],"link latency limit exceeded")
    return p95


def probes(local,peer,key,hosted):
    results=[]
    for _ in range(config()["probe_count"]):
        conn=http.client.HTTPConnection(peer,PORT,timeout=2,source_address=(local,0))
        try:
            start=time.monotonic()
            conn.request("GET","/probe",headers={"X-Bench-Link":key})
            r=conn.getresponse()
            require(r.status==200 and r.read(1025)==BODY,"synthetic response mismatch")
            results.append((time.monotonic()-start)*1000)
        finally: conn.close()
    return results


def validate_summary(row,rate):
    c=config()
    require(rate in set(c["capacity_rates"]+c["hosted_rates"]),"unknown rate")
    for k in ("valid","invalid","dropped","iterations","requests"):
        require(type(row.get(k)) is int and row[k]>=0,"invalid accounting")
    require(row["invalid"]==row["dropped"]==0 and row["valid"]==row["iterations"]==row["requests"]
            and rate*10<=row["valid"]<=rate*10+1,"incomplete offered iterations")
    lat=row["latency"]
    require(type(lat["count"]) is int and lat["count"]==row["valid"],"latency count mismatch")
    values=[lat[k] for k in ("p(50)","p(95)","p(99)")]
    require(all(type(v) in (int,float) and math.isfinite(v) and v>=0 for v in values)
            and values==sorted(values) and values[1]<=c["capacity_p95_ms"],"invalid or excessive latency")
    return {"valid":row["valid"],"invalid":0,"dropped":0,"p50_ms":values[0],"p95_ms":values[1],"p99_ms":values[2]}


def validate_headroom(samples,seconds):
    c=config()
    require(8<=len(samples)<=seconds+5,"insufficient generator sample coverage")
    for x in samples:
        require(set(x)=={"busy_pct","steal_pct","iowait_pct","available_bytes"},"invalid generator sample")
        for key,limit in (("busy_pct",c["max_generator_busy_pct"]),("steal_pct",c["max_steal_pct"]),
                          ("iowait_pct",c["max_iowait_pct"])):
            require(type(x[key]) in (int,float) and math.isfinite(x[key]) and 0<=x[key]<=limit,
                    "generator headroom limit exceeded")
        require(type(x["available_bytes"]) is int and x["available_bytes"]>=c["min_generator_available_bytes"],
                "generator memory headroom limit exceeded")


def stage(rate,peer,key,folder,hosted,evidence):
    folder.mkdir(mode=0o700)
    summary=folder/"summary.json"
    env={k:v for k,v in os.environ.items() if k in ("PATH","HOME","TMPDIR")}
    env.update(BENCH_LINK_RATE=str(rate),BENCH_LINK_ORIGIN=f"http://{peer}:{PORT}",
               BENCH_LINK_KEY=key,BENCH_LINK_SUMMARY=str(summary))
    exe=shutil.which("k6")
    require(exe and h.version(["k6","version"],r"\bk6 v(\d+\.\d+\.\d+)")=="2.4.0","pinned k6 version required")
    evidence.update(rate=rate,status="INCOMPLETE",samples=[])
    before=h.cpu_ticks(Path("/proc/stat").read_text())
    start=time.monotonic()
    child=subprocess.Popen([exe,"run","--new-machine-readable-summary=false","--quiet",
                            str(ROOT/"workloads/link-capacity.js")],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        while child.poll() is None:
            require(time.monotonic()-start<25,"generator stage deadline")
            time.sleep(1)
            after=h.cpu_ticks(Path("/proc/stat").read_text())
            sample=h.interval(before,after)
            before=after
            mem=h.memory(Path("/proc/meminfo").read_text())
            _,_,headroom=h.cgroup_observation()
            sample["available_bytes"]=min(mem["available_bytes"],headroom) if headroom is not None else mem["available_bytes"]
            evidence["samples"].append(sample)
        evidence["exit_code"]=child.returncode
        require(summary.is_file() and summary.stat().st_size<=65536,"missing raw generator summary")
        raw=summary.read_bytes()
        evidence["summary_sha256"]=hashlib.sha256(raw).hexdigest()
        measured=validate_summary(json.loads(raw),rate)
        evidence["measurement"]=measured
        require(child.returncode==0,"k6 nonzero exit")
        if not hosted: validate_headroom(evidence["samples"],10)
        evidence["headroom_status"]="NOT_APPLICABLE_SHARED_HOST" if hosted else "OBSERVED_REVIEW_REQUIRED"
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        evidence["elapsed_seconds"]=time.monotonic()-start


def reconcile(target,generator,session,now=None):
    now=int(time.time()) if now is None else now
    for mode,row in (("serve",target),("probe",generator)):
        require(row["kind"]=="PRIVATE_LINK_GENERATOR_DIAGNOSTIC" and row["mode"]==mode
                and row["status"]=="PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED" and row["ranked_ready"] is False
                and row["profile_sha256"]==profile_hash() and all(row[k]==v for k,v in session.items()),
                "link evidence session mismatch")
        require(isinstance(row["link_session_fingerprint"],str) and h.HEX64.fullmatch(row["link_session_fingerprint"]),
                "invalid link fingerprint")
        start,end=row["started_unix"],row["ended_unix"]
        require(type(start) is int and type(end) is int and 0<end-start<=155
                and 0<=now-end<=h.profile()["max_pair_age_seconds"],"invalid link window")
    require(target["link_session_fingerprint"]==generator["link_session_fingerprint"],"link session changed")
    require(target["started_unix"]-2<=generator["started_unix"] and
            generator["ended_unix"]<=target["ended_unix"]+2,"link windows not aligned")
    require(probe_p95(generator["probe_ms"])==generator["probe_p95_ms"],"probe evidence mismatch")
    rows=generator["stages"]
    require([r["rate"] for r in rows]==config()["capacity_rates"],"incomplete generator stages")
    count=config()["probe_count"]
    for row in rows:
        require(row["status"]=="DIAGNOSTIC_PASS" and row["exit_code"]==0 and
                row["headroom_status"]=="OBSERVED_REVIEW_REQUIRED" and
                type(row["elapsed_seconds"]) in (int,float) and 10<=row["elapsed_seconds"]<=25 and
                h.HEX64.fullmatch(row["summary_sha256"]),"invalid generator stage")
        m=row["measurement"]
        check={"valid":m["valid"],"invalid":m["invalid"],"dropped":m["dropped"],
               "iterations":m["valid"],"requests":m["valid"],
               "latency":{"count":m["valid"],"p(50)":m["p50_ms"],"p(95)":m["p95_ms"],"p(99)":m["p99_ms"]}}
        require(validate_summary(check,row["rate"])==m,"invalid generator measurement")
        validate_headroom(row["samples"],10)
        count+=m["valid"]
    t=target["target"]
    require(t["kind"]=="SYNTHETIC_LINK_TARGET" and t["hosted"] is False and t["ranked_ready"] is False
            and all(type(t[k]) is int for k in ("accepted","total","denied")) and
            t["accepted"]==t["total"]==count and t["denied"]==0,"target and generator counters differ")
    return {"kind":"PRIVATE_LINK_PAIR","status":"PRIVATE_LINK_PAIR_REVIEW_REQUIRED","ranked_ready":False,
            "source_commit":session["source_commit"],"source_tree":session["source_tree"],
            "host_receipt_sha256":session["host_receipt_sha256"],"profile_sha256":profile_hash(),
            "matched_requests":count,"highest_tested_rate":rows[-1]["rate"],
            "physical_host_independence":"NOT_ESTABLISHED","owner_approval":"REQUIRED",
            "independent_review":"REQUIRED","competitive_admission":"NOT_ESTABLISHED"}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("serve","probe","pair"))
    for k in ("local","peer","key-file"): p.add_argument("--"+k)
    p.add_argument("--out",required=True)
    p.add_argument("--target-receipt")
    p.add_argument("--probe-receipt")
    p.add_argument("--sut")
    p.add_argument("--generator")
    p.add_argument("--binary")
    p.add_argument("--hosted",action="store_true")
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    result={"kind":"PRIVATE_LINK_GENERATOR_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,
            "mode":a.mode,"competitive_admission":"NOT_ESTABLISHED","physical_host_independence":"NOT_ESTABLISHED"}
    try:
        require(a.confirm_disposable,"explicit disposable confirmation required")
        if a.mode=="pair":
            require(not a.hosted and not any((a.local,a.peer,a.key_file,a.binary)),"invalid pair arguments")
            sut,sh=receipt(a.sut)
            generator,gh=receipt(a.generator)
            target,th=receipt(a.target_receipt)
            probe,ph=receipt(a.probe_receipt)
            result=reconcile(target,probe,session_identity(sut,generator,sh,gh))
            result["link_receipt_sha256"]={"target":th,"generator":ph}
            h.write(a.out,result)
            return 0
        require(all((a.local,a.peer,a.key_file)) and not a.target_receipt and not a.probe_receipt,"explicit link arguments required")
        local,peer=addresses(a.local,a.peer,a.hosted)
        result.update(bind_session(a,"sut" if a.mode=="serve" else "generator"))
        route(local,peer,a.hosted)
        key=secret(a.key_file)
        result["profile_sha256"]=profile_hash()
        result["link_session_fingerprint"]=hmac.new(bytes.fromhex(key),("rb-link-v1:"+result.get("nonce","hosted")+":"+":".join(sorted((local,peer)))).encode(),hashlib.sha256).hexdigest()
        result["started_unix"]=int(time.time())
        if a.mode=="serve":
            require(a.binary is not None,"compiled synthetic target required")
            binary=Path(a.binary).resolve(strict=True)
            env={k:v for k,v in os.environ.items() if k in ("PATH","HOME","GITHUB_ACTIONS","RUNNER_ENVIRONMENT")}
            env["BENCH_LINK_KEY"]=key
            result["target_binary_sha256"]=hashlib.sha256(binary.read_bytes()).hexdigest()
            cmd=[str(binary),"--bind",local,"--peer",peer]+(["--hosted"] if a.hosted else [])
            # Private stdout contains only READY and counters; no request logs.
            done=subprocess.run(cmd,env=env,capture_output=True,text=True,timeout=155,check=True)
            lines=done.stdout.splitlines()
            require(len(lines)==2 and lines[0]=="READY","invalid target receipt")
            result["target"]=json.loads(lines[1])
            require(result["target"]["ranked_ready"] is False and result["target"]["denied"]==0
                    and result["target"]["accepted"]==result["target"]["total"],"target accounting failed")
        else:
            require(a.binary is None,"unexpected binary argument")
            result["probe_ms"]=probes(local,peer,key,a.hosted)
            result["probe_p95_ms"]=probe_p95(result["probe_ms"])
            folder=Path(a.out).resolve().parent/(Path(a.out).name+".stages")
            folder.mkdir(mode=0o700)
            rates=config()["hosted_rates" if a.hosted else "capacity_rates"]
            result["stages"]=[]
            for rate in rates:
                row={}
                result["stages"].append(row)
                stage(rate,peer,key,folder/str(rate),a.hosted,row)
            route(local,peer,a.hosted)
        result["ended_unix"]=int(time.time())
        result["status"]="HOSTED_LOOPBACK_DIAGNOSTIC_PASS" if a.hosted else "PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED"
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        result["failure_class"]=type(exc).__name__
    h.write(a.out,result)
    return 0 if result["status"]!="INCOMPLETE" else 2


if __name__=="__main__":
    raise SystemExit(main())
