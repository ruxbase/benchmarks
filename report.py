#!/usr/bin/env python3
"""Combine explicit diagnostic receipts into JSON and CSV; never rank platforms."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys

from bench import RANKED
from read_bench import validate_summary, validate_mode, MIXED_RESPONSE, ARRIVAL_SCHEDULER

KINDS={"POINT_READ_DIAGNOSTIC":"read","QUERY_DIAGNOSTIC":"query","MIXED_DIAGNOSTIC":"mixed"}
COLUMNS=("platform","mode","status","rate","seconds","trial","valid","invalid","dropped","goodput_ops_s","slo_goodput_ops_s","p50_ms","p95_ms","p99_ms","error_fraction","receipt_sha256","failure_counts")


def csv_rows(rows):
    """Serialize structured counters without losing historical missingness."""
    for row in rows:
        yield dict(row, failure_counts=json.dumps(row["failure_counts"],sort_keys=True,separators=(",",":"))
                   if "failure_counts" in row else "")


def finite(value):
    return type(value) in (int,float) and math.isfinite(value)


def extract(path):
    raw=Path(path).read_bytes()
    digest=hashlib.sha256(raw).hexdigest()
    r=json.loads(raw)
    if r.get("ranked_ready") is not False or r.get("kind") not in KINDS or r.get("platform") not in RANKED:
        raise ValueError("unsupported or non-diagnostic receipt")
    mode=KINDS[r["kind"]]
    if r.get("mode",mode)!=mode:
        raise ValueError("mode mismatch")
    rate,seconds,repeat=r["rate"],r["seconds"],r["repeat"]
    if type(rate) is not int or rate not in (10,100,250,500,1000,2500,5000) or type(seconds) is not int or not 10<=seconds<=45 or type(repeat) is not int or not 1<=repeat<=3:
        raise ValueError("invalid trial bounds")
    if not isinstance(r.get("fixture"),dict) or not isinstance(r.get("trials"),list):
        raise ValueError("missing fixture or trials")
    if len(r["trials"])>repeat:
        raise ValueError("too many trials")
    fixture=hashlib.sha256(json.dumps(r["fixture"],sort_keys=True,separators=(",",":")).encode()).hexdigest()
    response_contract=None
    if mode=="mixed":
        expected=MIXED_RESPONSE.get(r["platform"])
        response_contract=r.get("write_response_contract")
        # Legacy Ruxbase/Supabase receipts used full-record responses.
        if response_contract is None and expected=="full_record":
            response_contract=expected
        if expected is None or response_contract!=expected:
            raise ValueError("missing or mismatched mutation response contract")
    topology=r.get("topology","native_api")
    direct_mixed=topology=="direct_rest" and mode=="mixed"
    if topology not in ("native_api","direct_rest","official_envoy_gateway") or (topology!="native_api" and r["platform"]!="supabase"):
        raise ValueError("invalid receipt topology")
    if direct_mixed:
        if r.get("ci_direct_mixed") is not True or r["fixture"].get("post_count")!=4000 or r["fixture"].get("seed")!=42 or (
                rate,seconds,repeat,r.get("write_percent"),r.get("tenant"),r.get("owner"))!=(10,10,1,20,0,0):
            raise ValueError("invalid direct REST mixed receipt")
    elif "ci_direct_mixed" in r:
        raise ValueError("unexpected CI mixed marker")
    if topology=="official_envoy_gateway":
        if (r["fixture"].get("profile")!="small" or r["fixture"].get("post_count")!=4000
                or r["fixture"].get("seed")!=42):
            raise ValueError("invalid gateway fixture")
        if mode=="mixed":
            if (r.get("ci_gateway_mixed") is not True or "ci_gateway_read" in r
                    or (rate,seconds,repeat,r.get("write_percent"),r.get("tenant"),r.get("owner"))!=(10,10,1,20,0,0)):
                raise ValueError("invalid gateway mixed receipt")
        elif mode=="read":
            if (r.get("ci_gateway_read") is not True or "ci_gateway_mixed" in r
                    or rate not in (10,100,500) or (seconds,repeat,r.get("tenant"))!=(10,1,0)
                    or r.get("arrival_scheduler")!=ARRIVAL_SCHEDULER):
                raise ValueError("invalid gateway read receipt")
        else:
            raise ValueError("invalid gateway mode")
    elif "ci_gateway_mixed" in r or "ci_gateway_read" in r:
        raise ValueError("unexpected gateway marker")
    scheduler=r.get("arrival_scheduler","legacy_constant_arrival")
    if scheduler!=ARRIVAL_SCHEDULER and "arrival_scheduler" in r:
        raise ValueError("unknown receipt scheduler")
    group={"arrival_scheduler":scheduler,"topology":topology,"write_response_contract":response_contract,"platform":r["platform"],"mode":mode,"rate":rate,"seconds":seconds,
           "tenant":r["tenant"],"fixture_sha256":fixture,
           "write_percent":r.get("write_percent") if mode=="mixed" else None,
           "owner":r.get("owner") if mode=="mixed" else None,
           "slo_ms":r.get("slo_ms",20 if mode=="read" else 50)}
    rows=[]
    for i,t in enumerate(r["trials"],1):
        if t.get("trial")!=i or t.get("status") not in ("DIAGNOSTIC_PASS","FAIL","TIMEOUT","INVALID_EVIDENCE"):
            raise ValueError("invalid trial identity or status")
        row=dict(platform=r["platform"],mode=mode,status=t["status"],rate=rate,seconds=seconds,trial=i,receipt_sha256=digest)
        if "counts" in t:
            summary=dict(t["counts"],latency_ms=t["latency_ms"])
            if scheduler==ARRIVAL_SCHEDULER:
                if t.get("arrival_scheduler")!=scheduler:
                    raise ValueError("trial scheduler mismatch")
                summary["arrival_scheduler"]=scheduler
            elif "arrival_scheduler" in t:
                raise ValueError("unexpected trial scheduler")
            if "failure_counts" in t:
                summary["failure_counts"]=t["failure_counts"]
            result=validate_summary(summary,rate,seconds)
            if "failure_counts" in result:
                row["failure_counts"]=result["failure_counts"]
            if mode=="mixed":
                summary.update(t["mutation_counts"])
                result=validate_mode(summary,result,mode,{"write_percent":group["write_percent"]})
            if t["status"]=="DIAGNOSTIC_PASS" and (t.get("exit_code")!=0 or result["counts"]["invalid"] or result["counts"]["dropped"] or not result.get("mutation_verified",True)):
                raise ValueError("false successful trial")
            lat=result["latency_ms"] or {}
            row.update(valid=summary["valid"],invalid=summary["invalid"],dropped=summary["dropped"],
                       goodput_ops_s=result["valid_ops_per_second"],slo_goodput_ops_s=result["slo_goodput_per_second"],
                       p50_ms=lat.get("p(50)"),p95_ms=lat.get("p(95)"),p99_ms=lat.get("p(99)"),
                       error_fraction=result["error_fraction"])
        elif t["status"]=="DIAGNOSTIC_PASS":
            raise ValueError("successful trial missing measurements")
        rows.append(row)
    if r.get("status") not in ("DIAGNOSTIC_PASS","FAIL","INCOMPLETE"):
        raise ValueError("invalid receipt status")
    complete_pass=len(rows)==repeat and all(x["status"]=="DIAGNOSTIC_PASS" for x in rows)
    if (r["status"]=="DIAGNOSTIC_PASS")!=complete_pass:
        raise ValueError("receipt status mismatch")
    for i in range(len(rows)+1,repeat+1):
        rows.append(dict(platform=r["platform"],mode=mode,status="NOT_RUN",rate=rate,seconds=seconds,trial=i,receipt_sha256=digest))
    return group,rows


def combine(paths):
    groups={}
    seen=set()
    all_rows=[]
    for path in paths:
        group,rows=extract(path)
        digest=rows[0]["receipt_sha256"]
        if digest in seen:
            raise ValueError("duplicate receipt")
        seen.add(digest)
        key=json.dumps(group,sort_keys=True)
        entry=groups.setdefault(key,{"configuration":group,"trials":[]})
        entry["trials"].extend(rows)
        all_rows.extend(rows)
    summaries=[]
    for entry in groups.values():
        trials=entry["trials"]
        entry["all_trials_passed"]=all(t["status"]=="DIAGNOSTIC_PASS" for t in trials)
        # Never silently discard failures to produce a favorable median.
        if entry["all_trials_passed"]:
            for field in ("goodput_ops_s","slo_goodput_ops_s","p95_ms","p99_ms"):
                v=[t[field] for t in trials]
                if all(finite(x) for x in v):
                    entry[field]={"median":statistics.median(v),"min":min(v),"max":max(v)}
        summaries.append(entry)
    return {"kind":"DIAGNOSTIC_REPORT","ranked_ready":False,"ranking":None,
            "groups":summaries,"rows":all_rows,"receipt_count":len(seen)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--receipt",action="append",required=True)
    p.add_argument("--out",required=True)
    a=p.parse_args()
    try:
        result=combine(a.receipt)
        out=Path(a.out)
        out.mkdir(mode=0o700,parents=False,exist_ok=False)
        with (out/"report.json").open("x",encoding="utf-8") as f:
            json.dump(result,f,indent=2,allow_nan=False)
        with (out/"trials.csv").open("x",encoding="utf-8",newline="") as f:
            w=csv.DictWriter(f,fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(csv_rows(result["rows"]))
        print(json.dumps({"status":"DIAGNOSTIC_REPORT_WRITTEN","receipt_count":result["receipt_count"],"ranked_ready":False}))
        return 0
    except (ValueError,OSError,KeyError,TypeError,AttributeError):
        print("Report validation failed; no ranked report generated.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
