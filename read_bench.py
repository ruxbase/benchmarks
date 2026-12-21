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
from urllib.parse import urlsplit, urlencode

import dataset
import lan_diagnostic_authorization
from bench import RANKED, ROOT

RATES = (10, 100, 250, 500, 1000, 2500, 5000)
ARRIVAL_SCHEDULER = "finite_flat_v1"
MIXED_RESPONSE = {"ruxbase":"full_record", "supabase":"full_record", "trailbase":"empty_ack_then_readback"}
FIELDS = ("id", "tenant_id", "author_id", "category_id", "title", "body", "n", "published")


def target_origin(origin):
    # Explicit local-LAN diagnostic mode: only the pinned LAN bind is accepted, never loopback.
    if lan_diagnostic_authorization.ENV_FLAG in os.environ:
        return lan_diagnostic_authorization.check_lan_origin(
            origin, lan_diagnostic_authorization.load_identity())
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



def query_path(platform, threshold, limit):
    if platform == "ruxbase":
        return "/api/collections/bench_posts/records?" + urlencode({"filter":f"n >= {threshold}","sort":"n,id","page":1,"perPage":limit})
    if platform == "supabase":
        return "/rest/v1/bench_posts?" + urlencode({"n":f"gte.{threshold}","order":"n.asc,id.asc","limit":limit,"select":",".join(FIELDS)})
    if platform == "appwrite":
        # The native Query JSON contract names the field "attribute", not "column".
        queries=[{"method":"greaterThanEqual","attribute":"n","values":[threshold]},
                 {"method":"orderAsc","attribute":"n","values":[]},
                 {"method":"orderAsc","attribute":"$id","values":[]},
                 {"method":"limit","values":[limit]}]
        return "/v1/tablesdb/bench/tables/bench_posts/rows?" + urlencode([(f"queries[{i}]",json.dumps(q,separators=(",",":"))) for i,q in enumerate(queries)])
    if platform == "trailbase":
        return "/api/records/v1/bench_posts?" + urlencode({"filter[n][$gte]":threshold,"order":"n,logical_id","limit":limit})
    raise ValueError("unsupported platform")


def extend_plan(workload, mode, write_percent=20, owner=0):
    workload["mode"]=mode
    if mode=="read":
        return workload
    if mode=="query":
        # Compare full ordered results, without supplying a tenant filter:
        # the ordinary user's server-side authorization must constrain them.
        rows=[i["expected"] for i in workload["records"]]
        queries=[]
        for threshold in (0,250000,500000,750000):
            expected=sorted((r for r in rows if r["n"]>=threshold),key=lambda r:(r["n"],r["id"]))[:10]
            queries.append({"path":query_path(workload["platform"],threshold,10),"expected":expected})
        if not queries[0]["expected"]:
            raise ValueError("empty tenant fixture")
        workload["queries"]=queries
        workload["slo_ms"]=50
        return workload
    if mode!="mixed" or workload["platform"] not in MIXED_RESPONSE:
        raise ValueError("mixed diagnostic requires a verified owner-update contract")
    if write_percent not in (5,20,50) or owner not in (0,1):
        raise ValueError("invalid mix or owner")
    # Keep the mutation trial bounded and assign a unique row to every possible
    # write including the extra terminal scheduler tick. Reads use disjoint rows.
    if workload["rate"] != 10 or workload["seconds"]>15:
        raise ValueError("mixed diagnostic limited to 10 RPS and 10..15 seconds")
    max_writes=((workload["rate"]*workload["seconds"]+1)*write_percent)//100
    owner_id=dataset.record_id("u",workload["tenant"]*2+owner)
    owned=[i for i in workload["records"] if i["expected"]["author_id"]==owner_id]
    if max_writes<1 or len(owned)<max_writes:
        raise ValueError("insufficient distinct owned records for this mix")
    writes=[]
    for i,item in enumerate(owned[:max_writes]):
        original=item["expected"]
        replacement=dict(original,title=f"Bench mixed update {i:010d}")
        if replacement["title"]==original["title"]:
            raise ValueError("mutation must change data")
        writes.append({"path":item["path"],"expected":original,"updated":replacement})
    reserved={i["expected"]["id"] for i in writes}
    workload["reads"]=[i for i in workload["records"] if i["expected"]["id"] not in reserved]
    if not workload["reads"]:
        raise ValueError("no disjoint read records")
    workload["write_response_contract"]=MIXED_RESPONSE[workload["platform"]]
    workload["writes"]=writes
    workload["write_percent"]=write_percent
    workload["owner"]=owner
    workload["slo_ms"]=50
    return workload


def validate_mode(summary, result, mode, workload):
    if mode!="mixed":
        return result
    names=("write_attempts","valid_writes","persisted_writes","restored_writes","restore_failures")
    if any(type(summary.get(k)) is not int or summary[k]<0 for k in names):
        raise ValueError("missing mutation evidence")
    counts=result["counts"]
    expected=counts["iterations"]*workload["write_percent"]//100
    if summary["write_attempts"]!=expected or summary["valid_writes"]>summary["write_attempts"]:
        raise ValueError("write accounting mismatch")
    if summary["valid_writes"]>counts["valid"]:
        raise ValueError("write successes exceed successes")
    result["mutation_counts"]={k:summary[k] for k in names}
    result["mutation_verified"]=(summary["write_attempts"]==summary["valid_writes"]==
        summary["persisted_writes"]==summary["restored_writes"] and summary["restore_failures"]==0)
    return result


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


FAILURE_KEYS=("semantic_mismatch","transport_timeout","transport_other","http_429","http_5xx","http_other")


def validate_failures(summary, *, required=False):
    if "failure_counts" not in summary:
        if required:
            raise ValueError("missing failure classification")
        return None  # Historical receipts cannot be retroactively classified.
    counts=summary["failure_counts"]
    if not isinstance(counts,dict) or set(counts)!=set(FAILURE_KEYS) or any(
            type(v) is not int or v<0 for v in counts.values()) or sum(counts.values())!=summary["invalid"]:
        raise ValueError("failure classification accounting mismatch")
    return dict(counts)


def validate_summary(summary, rate, seconds):
    keys=("valid","invalid","dropped","within_slo","iterations")
    if any(type(summary.get(k)) is not int or summary[k]<0 for k in keys):
        raise ValueError("missing or invalid counter evidence")
    nominal=rate*seconds
    observed=summary["iterations"]+summary["dropped"]
    if summary["valid"]+summary["invalid"] != summary["iterations"]:
        raise ValueError("completed iteration accounting mismatch")
    # Historical constant-arrival receipts retain their original contract.
    # New finite-flat receipts must reconcile exactly, including dropped offers.
    scheduler=summary.get("arrival_scheduler")
    if "arrival_scheduler" in summary and scheduler!=ARRIVAL_SCHEDULER:
        raise ValueError("unknown arrival scheduler")
    if observed not in ((nominal,) if scheduler==ARRIVAL_SCHEDULER else (nominal,nominal+1)):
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
    failures=validate_failures(summary)
    return {**({"arrival_scheduler":scheduler} if scheduler is not None else {}),
             **({"failure_counts":failures} if failures is not None else {}),
             "valid_ops_per_second":summary["valid"]/seconds,
            "slo_goodput_per_second":summary["within_slo"]/seconds,
            "error_fraction":(summary["invalid"]+summary["dropped"])/observed,
            "nominal_offers":nominal,"observed_offers":observed,"terminal_tick_delta":observed-nominal,
            "latency_ms":latency,"counts":{k:summary[k] for k in keys}}


def direct_rest_plan(workload, *, allow_ci_mixed=False):
    """Hosted CI direct PostgREST only; gateway remains the normal contract."""
    modes=("mixed",) if allow_ci_mixed is True else ("read","query")
    if workload["platform"]!="supabase" or workload["mode"] not in modes or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise ValueError("direct REST requires hosted CI and explicit mode admission")
    if allow_ci_mixed and (workload["rate"],workload["seconds"],workload["write_percent"],workload["tenant"],workload["owner"])!=(10,10,20,0,0):
        raise ValueError("direct REST mixed requires bounded CI contract")
    seen=set()
    for item in [*workload["records"],workload["foreign"],*workload.get("queries",[]),
                 *workload.get("reads",[]),*workload.get("writes",[])]:
        if id(item) in seen:
            continue
        seen.add(id(item))
        if not item["path"].startswith("/rest/v1/"):
            raise ValueError("invalid gateway path")
        item["path"]=item["path"].removeprefix("/rest/v1")
    workload["topology"]="direct_rest"
    if allow_ci_mixed:
        workload["ci_direct_mixed"]=True
    return workload


def gateway_mixed_plan(workload,manifest):
    """Explicit hosted full-gateway diagnostic, never competitive admission."""
    if (os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"
            or workload["platform"]!="supabase" or workload["origin"]!="http://127.0.0.1:18080"
            or workload["mode"]!="mixed" or workload.get("topology","native_api")!="native_api"
            or "ci_direct_mixed" in workload or manifest.get("profile")!="small"
            or manifest.get("post_count")!=4000 or manifest.get("seed")!=42
            or (workload["rate"],workload["seconds"],workload["write_percent"],workload["tenant"],workload["owner"])!=(10,10,20,0,0)):
        raise ValueError("explicit bounded hosted gateway mixed contract required")
    for item in [*workload["records"],workload["foreign"],*workload["reads"],*workload["writes"]]:
        if not item["path"].startswith("/rest/v1/bench_posts?"):
            raise ValueError("mixed gateway route mismatch")
    workload.update(topology="official_envoy_gateway",ci_gateway_mixed=True)
    return workload


def gateway_read_plan(workload,manifest):
    if (os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"
            or workload["platform"]!="supabase" or workload["origin"]!="http://127.0.0.1:18080"
            or workload["mode"]!="read" or workload.get("topology","native_api")!="native_api"
            or "ci_direct_mixed" in workload or "ci_gateway_mixed" in workload
            or manifest.get("profile")!="small" or manifest.get("post_count")!=4000 or manifest.get("seed")!=42
            or workload["rate"] not in (10,100,500) or (workload["seconds"],workload["tenant"])!=(10,0)):
        raise ValueError("explicit bounded hosted gateway ladder required")
    for item in [*workload["records"],workload["foreign"]]:
        if not item["path"].startswith("/rest/v1/bench_posts?"):
            raise ValueError("gateway read route mismatch")
    workload.update(topology="official_envoy_gateway",ci_gateway_read=True)
    return workload


def run(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed, mode='read', write_percent=20, owner=0, output=None, *, direct_rest=False, ci_direct_mixed=False, ci_gateway_mixed=False, ci_gateway_read=False, remote_admission=None):
    if not confirmed or type(repeat) is not int or not 1<=repeat<=3:
        raise ValueError("disposable confirmation and 1..3 repeats required")
    remote=None
    if remote_admission is not None:
        import remote_transport
        if not isinstance(remote_admission,remote_transport.Admission) or any((direct_rest,ci_direct_mixed,ci_gateway_mixed,ci_gateway_read)):
            raise ValueError("explicit private admission required; hosted modes excluded")
        if getattr(remote_admission,"exploratory",False):
            import exploratory_trial
            exploratory_trial.check_exploratory_workload(mode,rate,seconds,repeat,platform=platform,
                                        allow_mutations=remote_admission.allow_mutations)
        else:
            remote_transport.check_workload(mode,rate,seconds,repeat,platform=platform,
                                        allow_mutations=remote_admission.allow_mutations)
        if mode=="mixed" and (write_percent,owner,tenant)!=(20,0,0):
            raise ValueError("remote mixed requires canonical 80/20 owner-zero cohort")
        remote=remote_admission.validate(origin)
    manifest=dataset.verify(fixture)
    if remote is not None:
        import fixture_admission
        fixture_admission.scope(manifest)
    # Build the same canonical paths and budgets. Only the explicitly
    # validated private transport may replace the loopback destination.
    workload=extend_plan(plan(platform,origin if remote is None else "http://127.0.0.1:18090",manifest,tenant,rate,seconds),mode,write_percent,owner)
    if remote is not None:
        workload.update(origin=origin,private_remote=True)
    if ci_direct_mixed and (not direct_rest or mode!="mixed" or manifest["post_count"]!=4000 or manifest["seed"]!=42):
        raise ValueError("invalid CI-only mixed fixture or mode")
    if ci_gateway_read:
        if direct_rest or ci_direct_mixed or ci_gateway_mixed or repeat!=1:
            raise ValueError("conflicting gateway read flags")
        gateway_read_plan(workload,manifest)
    if ci_gateway_mixed:
        if direct_rest or ci_direct_mixed or repeat!=1:
            raise ValueError("conflicting gateway mixed flags")
        gateway_mixed_plan(workload,manifest)
    if direct_rest:
        direct_rest_plan(workload,allow_ci_mixed=ci_direct_mixed)
    if mode=="mixed" and repeat!=1:
        raise ValueError("mixed diagnostic requires one repetition; verify restoration before another")
    env={k:v for k,v in os.environ.items() if k in ("PATH","HOME","SYSTEMROOT","TMPDIR","SSL_CERT_FILE","SSL_CERT_DIR")}
    env.update(credentials(platform))
    exe=shutil.which("k6")
    if not exe:
        raise ValueError("k6 not installed")
    if output is None:
        root=ROOT/"results"
        root.mkdir(mode=0o700,exist_ok=True)
        out=Path(tempfile.mkdtemp(prefix=mode+"-diagnostic-",dir=root))
    else:
        out=Path(output)
        out.mkdir(mode=0o700,parents=False,exist_ok=False)
    plan_file=out/"plan.json"
    plan_file.write_text(json.dumps(workload,separators=(",",":")))
    env["BENCH_READ_PLAN"]=str(plan_file)
    receipt={"status":"INCOMPLETE","kind":{"read":"POINT_READ_DIAGNOSTIC","query":"QUERY_DIAGNOSTIC","mixed":"MIXED_DIAGNOSTIC"}[mode], "mode":mode,"write_percent":write_percent if mode=="mixed" else None,"slo_ms":workload["slo_ms"],"ranked_ready":False,
             "platform":platform,"rate":rate,"seconds":seconds,"tenant":tenant,"owner":owner if mode=="mixed" else None,"repeat":repeat,
             "write_response_contract":workload.get("write_response_contract"),
             "topology":workload.get("topology","native_api"),"fixture":manifest,"plan_sha256":hashlib.sha256(plan_file.read_bytes()).hexdigest(),"trials":[],
             "arrival_scheduler":ARRIVAL_SCHEDULER}
    if remote is not None:
        # Separate receipt kind deliberately prevents accidental pooling
        # with local diagnostics by the existing report extractor.
        receipt.update(kind="PRIVATE_REMOTE_"+mode.upper()+"_DIAGNOSTIC",remote_transport=remote)
        if mode=="mixed":
            receipt["fixture_reuse"]="DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED"
    if ci_direct_mixed:
        receipt["ci_direct_mixed"]=True
    if ci_gateway_mixed:
        receipt["ci_gateway_mixed"]=True
    if ci_gateway_read:
        receipt["ci_gateway_read"]=True
    def save():
        (out/"receipt.json").write_text(json.dumps(receipt,indent=2,allow_nan=False)+"\n")
    save()
    for i in range(repeat):
        summary=out/f"trial-{i+1}.json"
        env["BENCH_SUMMARY_PATH"]=str(summary)
        trial={"trial":i+1,"status":"FAIL"}
        stage="K6_EXECUTION"
        sampler=None
        try:
            import aligned_native
            sampler=aligned_native.for_trial(platform) if remote is None else None
            if remote is not None:
                stage="PRIVATE_ROUTE_BEFORE"
                if remote_admission.validate(origin)!=remote:
                    raise ValueError("private transport evidence changed")
            if sampler is not None:
                stage="ALIGNED_RESOURCE_START"
                sampler.start()
            stage="K6_EXECUTION"
            try:
                proc=subprocess.run([exe,"run","--new-machine-readable-summary=false","--quiet",str(ROOT/"workloads/point-read.js")],env=env,
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=seconds+(65 if mode=='mixed' else 35),check=False)
            finally:
                if sampler is not None:
                    sampler.stop()
            trial["exit_code"]=proc.returncode
            if remote is not None:
                stage="PRIVATE_ROUTE_AFTER"
                if remote_admission.validate(origin)!=remote:
                    raise ValueError("private transport evidence changed")
                trial["private_route_rechecked"]=True
            if summary.is_file():
                stage="SUMMARY_PARSE"
                raw=json.loads(summary.read_text())
                stage="SCENARIO_TIMESTAMP"
                start_ms=raw.get("scenario_start_ms")
                if type(start_ms) is not int or start_ms<=0:
                    raise ValueError("missing scenario start timestamp")
                trial["measurement_window"]={"start_unix_ms":start_ms,"end_unix_ms":start_ms+seconds*1000,"kind":"k6_nominal_arrival_window"}
                stage="FAILURE_ACCOUNTING"
                validate_failures(raw,required=True)
                stage="SUMMARY_VALIDATION"
                if raw.get("arrival_scheduler")!=ARRIVAL_SCHEDULER:
                    raise ValueError("missing finite scheduler evidence")
                trial.update(validate_mode(raw,validate_summary(raw,rate,seconds),mode,workload))
                if remote is not None:
                    stage="PRIVATE_POST_AUTHORIZATION"
                    if type(raw.get("private_post_checks")) is not int or raw["private_post_checks"]!=3:
                        raise ValueError("missing private post-authorization evidence")
                    trial["private_post_checks"]=3
                if proc.returncode==0 and trial["counts"]["invalid"]==0 and trial["counts"]["dropped"]==0 and trial.get("mutation_verified",True):
                    trial["status"]="DIAGNOSTIC_PASS"
            else:
                trial["failure_stage"]="SUMMARY_MISSING"
        except subprocess.TimeoutExpired:
            trial.update(status="TIMEOUT",failure_stage=stage,failure_class="TimeoutExpired")
        except (ValueError,OSError,TypeError,KeyError,subprocess.SubprocessError) as exc:
            trial.update(status="INVALID_EVIDENCE",failure_stage=stage,failure_class=type(exc).__name__)
        if sampler is not None:
            try:
                trial["aligned_resources"]=sampler.finish(trial.get("measurement_window"),out/f"resource-trial-{i+1}.json",receipt["plan_sha256"])
            except (ValueError,OSError,TypeError,KeyError) as exc:
                trial.update(status="INVALID_EVIDENCE",failure_stage="ALIGNED_RESOURCE_VALIDATION",failure_class=type(exc).__name__)
        receipt["trials"].append(trial)
        save()
        if mode=="mixed" and trial["status"]!="DIAGNOSTIC_PASS":
            break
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
    p.add_argument("--mode",choices=("read","query","mixed"),default="read")
    p.add_argument("--write-percent",type=int,choices=(5,20,50),default=20)
    p.add_argument("--owner",type=int,choices=(0,1),default=0)
    p.add_argument("--out",help="new private output directory")
    a=p.parse_args()
    try:
        return run(a.platform,a.origin,a.dataset,a.tenant,a.rate,a.seconds,a.repeat,a.confirm_disposable,a.mode,a.write_percent,a.owner,a.out)
    except (ValueError,OSError,TypeError,KeyError):
        print("Point-read diagnostic input/environment failure; no credentials printed.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
