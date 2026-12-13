#!/usr/bin/env python3
"""Bounded k6 point-read diagnostic using the same canonical records across BaaS."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

import dataset
from bench import RANKED, ROOT

RATES = (10, 100, 500, 1000, 2500, 5000)
FIELDS = ("id", "tenant_id", "author_id", "category_id", "title", "body", "n", "published")


def target_origin(origin):
    u = urlsplit(origin)
    if u.scheme != "http" or not u.hostname or u.username is not None or u.password is not None or u.path or u.query or u.fragment:
        raise ValueError("local literal HTTP origin required")
    if not ipaddress.ip_address(u.hostname).is_loopback or u.port is None or not 1024 <= u.port <= 65535:
        raise ValueError("local loopback port required")
    if origin != f"http://{'['+u.hostname+']' if ':' in u.hostname else u.hostname}:{u.port}":
        raise ValueError("origin must be canonical")
    return origin


def record_path(platform, row):
    logical = row["id"]
    if not re.fullmatch(r"p[0-9a-f]{14}", logical):
        raise ValueError("invalid logical post")
    if platform == "ruxbase":
        return "/api/collections/bench_posts/records/" + logical
    if platform == "supabase":
        return "/rest/v1/bench_posts?id=eq." + logical + "&select=" + ",".join(FIELDS)
    if platform == "appwrite":
        return "/v1/tablesdb/bench/tables/bench_posts/rows/" + logical
    if platform == "trailbase":
        return "/api/records/v1/bench_posts/" + str(int(logical[1:],16)+1)
    raise ValueError("unsupported platform")


def plan(platform, origin, manifest, tenant, rate, seconds):
    if platform not in RANKED or type(tenant) is not int or not 0 <= tenant < dataset.TENANTS:
        raise ValueError("invalid platform or tenant")
    if rate not in RATES or type(seconds) is not int or not 10 <= seconds <= 45:
        raise ValueError("invalid bounded workload")
    target_origin(origin)
    if manifest["profile"] not in ("small","medium"):
        raise ValueError("large profile not enabled for bounded diagnostics")
    rows = []
    foreign = None
    for row in dataset.rows("posts",manifest["post_count"],manifest["seed"]):
        if row["tenant_id"] == dataset.record_id("t",tenant):
            rows.append({"path":record_path(platform,row),"expected":row})
        elif foreign is None:
            foreign = {"path":record_path(platform,row),"expected":row}
    if not rows or not foreign:
        raise ValueError("missing tenant fixtures")
    return {"platform":platform,"origin":origin,"tenant":tenant,"rate":rate,"seconds":seconds,
            "records":rows,"foreign":foreign,"slo_ms":20,"ranked_ready":False}


def credentials(platform):
    names = ["BENCH_USER_TOKEN"]
    if platform=="supabase":
        names.append("BENCH_SUPABASE_ANON_KEY")
    if platform=="appwrite":
        names.append("BENCH_APPWRITE_PROJECT")
    values={}
    for n in names:
        value=os.environ.get(n,"")
        if not value or len(value)>8192 or re.search(r"[\r\n]",value):
            raise ValueError("missing or invalid credential")
        values[n]=value
    # These are operator-supplied ordinary-user credentials. The preflight
    # rejects foreign access rather than claiming token provenance.
    return values


def validate_summary(summary, rate, seconds):
    keys=("valid","invalid","dropped","within_slo","iterations")
    if any(type(summary.get(k)) is not int or summary[k]<0 for k in keys):
        raise ValueError("missing or invalid counter evidence")
    nominal=rate*seconds
    observed=summary["iterations"]+summary["dropped"]
    if summary["valid"]+summary["invalid"] != summary["iterations"]:
        raise ValueError("completed iteration accounting mismatch")
    # The k6 v2.4 constant-arrival-rate executor may select the terminal
    # timer tick before the duration cancellation when both are ready.
    # Retain the extra observed offer; never allow a missing offer or >1 extra.
    if observed not in (nominal,nominal+1):
        raise ValueError("offered iteration accounting mismatch")
    if summary["within_slo"]>summary["valid"]:
        raise ValueError("invalid SLO counter")
    latency=summary.get("latency_ms")
    if summary["valid"]:
        if not isinstance(latency,dict) or latency.get("count")!=summary["valid"]:
            raise ValueError("latency sample count mismatch")
        for k in ("p(50)","p(95)","p(99)"):
            v=latency.get(k)
            if type(v) not in (int,float) or not 0<=v<float("inf"):
                raise ValueError("invalid percentile")
        if not latency["p(50)"]<=latency["p(95)"]<=latency["p(99)"]:
            raise ValueError("invalid percentile order")
    elif latency is not None:
        raise ValueError("latency without successful samples")
    return {"valid_ops_per_second":summary["valid"]/seconds,
            "slo_goodput_per_second":summary["within_slo"]/seconds,
            "error_fraction":(summary["invalid"]+summary["dropped"])/observed,
            "nominal_offers":nominal,"observed_offers":observed,"terminal_tick_delta":observed-nominal,
            "latency_ms":latency,"counts":{k:summary[k] for k in keys}}


def run(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed):
    if not confirmed or type(repeat) is not int or not 1<=repeat<=3:
        raise ValueError("disposable confirmation and 1..3 repeats required")
    manifest=dataset.verify(fixture)
    workload=plan(platform,origin,manifest,tenant,rate,seconds)
    env={k:v for k,v in os.environ.items() if k in ("PATH","HOME","SYSTEMROOT","TMPDIR","SSL_CERT_FILE","SSL_CERT_DIR")}
    env.update(credentials(platform))
    exe=shutil.which("k6")
    if not exe:
        raise ValueError("k6 not installed")
    root=ROOT/"results"
    root.mkdir(mode=0o700,exist_ok=True)
    out=Path(tempfile.mkdtemp(prefix="point-read-",dir=root))
    plan_file=out/"plan.json"
    plan_file.write_text(json.dumps(workload,separators=(",",":")))
    env["BENCH_READ_PLAN"]=str(plan_file)
    receipt={"status":"INCOMPLETE","kind":"POINT_READ_DIAGNOSTIC","ranked_ready":False,
             "platform":platform,"rate":rate,"seconds":seconds,"tenant":tenant,"repeat":repeat,
             "fixture":manifest,"plan_sha256":hashlib.sha256(plan_file.read_bytes()).hexdigest(),"trials":[]}
    def save():
        (out/"receipt.json").write_text(json.dumps(receipt,indent=2,allow_nan=False)+"\n")
    save()
    for i in range(repeat):
        summary=out/f"trial-{i+1}.json"
        env["BENCH_SUMMARY_PATH"]=str(summary)
        trial={"trial":i+1,"status":"FAIL"}
        try:
            proc=subprocess.run([exe,"run","--new-machine-readable-summary=false","--quiet",str(ROOT/"workloads/point-read.js")],env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=seconds+20,check=False)
            trial["exit_code"]=proc.returncode
            if summary.is_file():
                trial.update(validate_summary(json.loads(summary.read_text()),rate,seconds))
                if proc.returncode==0 and trial["counts"]["invalid"]==0 and trial["counts"]["dropped"]==0:
                    trial["status"]="DIAGNOSTIC_PASS"
        except subprocess.TimeoutExpired:
            trial["status"]="TIMEOUT"
        except (ValueError,OSError,TypeError,KeyError):
            trial["status"]="INVALID_EVIDENCE"
        receipt["trials"].append(trial)
        save()
    receipt["status"]="DIAGNOSTIC_PASS" if all(t["status"]=="DIAGNOSTIC_PASS" for t in receipt["trials"]) else "FAIL"
    save()
    print(f"{receipt['status']}: {out}")
    return 0 if receipt["status"]=="DIAGNOSTIC_PASS" else 1


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--platform",choices=RANKED,required=True)
    p.add_argument("--origin",required=True)
    p.add_argument("--dataset",required=True)
    p.add_argument("--tenant",type=int,default=0)
    p.add_argument("--rate",type=int,choices=RATES,default=10)
    p.add_argument("--seconds",type=int,default=10)
    p.add_argument("--repeat",type=int,default=1)
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    try:
        return run(a.platform,a.origin,a.dataset,a.tenant,a.rate,a.seconds,a.repeat,a.confirm_disposable)
    except (ValueError,OSError,TypeError,KeyError):
        print("Point-read diagnostic input/environment failure; no credentials printed.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
