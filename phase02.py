#!/usr/bin/env python3
"""Same-run hosted diagnostic coverage report. No competitive or release verdict."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys

import read_bench
import storage_repeat

PLATFORMS=("ruxbase","supabase","appwrite","trailbase")
SOURCES=(*PLATFORMS,"resources")
SCENARIOS=("B01","B02","B03","B04","B05","B06","B07","B08")
HEX=re.compile(r"[0-9a-f]{64}")
KEYS={"ruxbase":("seed","auth","timed","mixed","features"),
      **{p:("live",) for p in SOURCES if p!="ruxbase"}}
OK=("DIAGNOSTIC_PASS","NOT_EQUIVALENT","LIMIT_OBSERVED","OBSERVED_AVAILABILITY_FAILURE","ENGINE_DIAGNOSTIC_ONLY")


def need(condition):
    if not condition:
        raise ValueError("diagnostic evidence mismatch")


def exact(obj,**fields):
    need(isinstance(obj,dict))
    for key,want in fields.items():
        need(type(obj.get(key)) is type(want) and obj[key]==want)


def passed(obj,platform=None):
    exact(obj,status="DIAGNOSTIC_PASS",ranked_ready=False)
    if platform is not None:
        exact(obj,platform=platform)


def rounds(obj,n,*,round_status="PASS"):
    exact(obj,completed_rounds=n)
    need(len(obj["rounds"])==n)
    for i,row in enumerate(obj["rounds"],1):
        exact(row,round=i,status=round_status)
    return obj["rounds"]


def crud_summary(obj,platform):
    """CRUD rounds are full diagnostic receipts, not wrapper PASS records."""
    passed(obj,platform)
    exact(obj,kind="REPEATED_CREATE_READ_DELETE_DIAGNOSTIC",cleanup="PASS",cap_seconds=120)
    need(finite(obj["elapsed_seconds"]) and obj["elapsed_seconds"]<=120)
    seen=set()
    for row in rounds(obj,4,round_status="DIAGNOSTIC_PASS"):
        passed(row,platform)
        exact(row,kind="ORDINARY_CREATE_READ_DELETE_DIAGNOSTIC",created=1,read_verified=2,deleted=1,
              create_denied=4,read_denied=2,delete_denied=3,cleanup="PASS")
        ident=row["synthetic_record_id"]
        need(isinstance(ident,str) and re.fullmatch(r"x[0-9a-f]{14}",ident) is not None and ident not in seen)
        seen.add(ident)
        checks=row["checks"]
        expected={"forbidden_create":4,"owner_create":1,"authorized_read":2,
                  "forbidden_read":2,"forbidden_delete":3,"owner_delete":1}
        observed={}
        for check in checks:
            exact(check,status="PASS")
            name=check["kind"]
            need(name in expected)
            observed[name]=observed.get(name,0)+1
        need(observed==expected)
    return {"state":"DIAGNOSTIC_PASS","rounds":4}


def finite(v):
    return type(v) in (int,float) and math.isfinite(v) and v>=0


def digest(v):
    need(isinstance(v,str) and HEX.fullmatch(v) is not None)
    return v


def stage(fn):
    try:
        return fn()
    except (ValueError,TypeError,KeyError,IndexError,AttributeError):
        return {"state":"INCOMPLETE"}


def summary(platform,data):
    if platform=="resources":
        def resource():
            a=data["live"]
            passed(a)
            exact(a,resources_requested=True)
            timed=[s for s in a["stages"] if s["name"] in ("read","query","mixed")]
            need([s["name"] for s in timed]==["read","query","mixed"])
            samples={}
            for s in timed:
                exact(s,state="DIAGNOSTIC_PASS",resource_status="DIAGNOSTIC_CAPTURED")
                n=s["resources"]["samples_in_window"]
                need(type(n) is int and n>=2)
                samples[s["name"]]=n
            return {"state":"ENGINE_DIAGNOSTIC_ONLY","samples":samples}
        return {"B06":stage(resource)}
    posts=200 if platform=="appwrite" else 4000
    live=data.get("live",{})
    f=data.get("features",{}) if platform=="ruxbase" else live.get("seed",{}) if platform=="appwrite" else live
    timed=data.get("timed",{}) if platform=="ruxbase" else f.get("timed",{})
    mixed=data.get("mixed",{}) if platform=="ruxbase" else f.get("timed_mixed",{})
    auth=data.get("auth",{}) if platform=="ruxbase" else f.get("auth_concurrency",{})
    fixture=data.get("seed",{}).get("fixture",{}) if platform=="ruxbase" else live.get("fixture",{})
    topology="direct_rest" if platform=="supabase" else "native_api"
    def b01():
        if platform=="appwrite":
            a=f["create_read_delete"]
            passed(a)
            exact(a,disposition="NOT_EQUIVALENT",native_crud_enabled=False,cleanup="PASS")
            need(any(x.get("outcome")=="ACCEPTED_PERSISTED" for x in a["probes"].values()))
            return {"state":"NOT_EQUIVALENT"}
        return crud_summary(f["repeated_crud"],platform)
    def b02():
        if platform=="appwrite":
            a=f["write_contract"]
            passed(a)
            exact(a,disposition="NOT_EQUIVALENT",native_mixed_enabled=False,restored=True,canonical_read_only_verified=True)
            need(any(x.get("outcome")=="MUTABLE" for x in a["probes"].values()))
            return {"state":"NOT_EQUIVALENT"}
        passed(mixed,platform)
        exact(mixed,rate=10,seconds_per_trial=10,write_percent=20,measured_updates=60,
              independently_verified_before=posts,topology=topology,response_contract=read_bench.MIXED_RESPONSE[platform])
        exact(mixed["fixture"],post_count=posts,seed=42)
        need(mixed["fixture"]==fixture)
        reads=0
        for row in rounds(mixed,3):
            exact(row,exit_code=0,independently_verified_after=posts)
            m=row["measurement"]
            counts=m["counts"]
            exact(counts,invalid=0,dropped=0)
            need(type(counts["valid"]) is int and counts["valid"] in (100,101))
            exact(counts,iterations=counts["valid"])
            exact(m["mutation_counts"],write_attempts=20,valid_writes=20,persisted_writes=20,restored_writes=20,restore_failures=0)
            need(read_bench.validate_failures(dict(counts,failure_counts=m["failure_counts"]),required=True)==m["failure_counts"])
            exact(m,measured_reads=counts["valid"]-20,measured_updates=20)
            for key in ("receipt_sha256","summary_sha256","plan_sha256"):
                digest(m[key])
            reads+=m["measured_reads"]
        exact(mixed,measured_reads=reads)
        return {"state":"DIAGNOSTIC_PASS","rounds":3,"reads":reads,"updates":60}
    def timed_read_query():
        passed(timed,platform)
        exact(timed,rate=10,seconds_per_trial=10,fixture_posts=posts,topology=topology)
        need([t["mode"] for t in timed["trials"]]==["read","query"])
        for t in timed["trials"]:
            exact(t,status="DIAGNOSTIC_PASS",exit_code=0)
            m=t["measurement"]
            exact(m,invalid=0,dropped=0)
            need(type(m["valid"]) is int and m["valid"] in (100,101))
            digest(t["receipt_sha256"]); digest(t["summary_sha256"])
    def b03():
        timed_read_query()
        a=f["pagination"]; b=f["relations"]
        passed(a,platform); passed(b,platform)
        need(type(a["checked_pages"]) is int and a["checked_pages"]>0)
        exact(b,graphs=4,verified_records=12,verified_links=8,foreign_denied=12,anonymous_denied=12)
        return {"state":"DIAGNOSTIC_PASS","pages":a["checked_pages"],"graphs":4,"timed_trials":2}
    def b04():
        passed(auth,platform)
        exact(auth,planned=8,passed=8,failed=0,not_run=0,within_cap=True,fixture_post_count=posts)
        need(len(auth["attempts"])==8)
        for i,row in enumerate(auth["attempts"]):
            exact(row,slot=i,status="DIAGNOSTIC_PASS",cross_tenant_denied=True,anonymous_denied=True)
            need(bool(row["session_cleanup"]))
        return {"state":"DIAGNOSTIC_PASS","logins":8}
    def b05():
        a=f["repeated_realtime"]
        passed(a,platform)
        exact(a,acknowledged_mutations=12,expected_pairs=18,received_pairs=18,restored_posts=6)
        for row in rounds(a,3):
            x=row["receipt"]
            exact(x,status="DIAGNOSTIC_PASS",acknowledged_mutations=4,expected_pairs=6,received_pairs=6,missing=0,duplicates=0,unexpected=0,restored_posts=2)
        return {"state":"DIAGNOSTIC_PASS","rounds":3,"pairs":18,
                "producer":"scoped_setup_key_diagnostic_only" if platform=="appwrite" else "ordinary_owner"}
    def b07():
        timed_read_query()
        a=timed["ladder"]
        exact(a,platform=platform,ranked_ready=False,topology=topology)
        need([s["rate"] for s in a["steps"]]==[10,100,500])
        states=[s["state"] for s in a["steps"]]
        highest=a["highest_passing_tested_rate"]
        need(a["saturation_rate"] is None)
        disposition=timed["ladder_evidence_status"]
        if disposition=="DIAGNOSTIC_PASS":
            exact(a,status="DIAGNOSTIC_PASS",highest_passing_tested_rate=500)
            need(states==["STEP_PASS"]*3)
        else:
            need(disposition in ("LIMIT_OBSERVED","OBSERVED_AVAILABILITY_FAILURE"))
            need(type(highest) is int and highest in (10,100))
            idx=[10,100,500].index(highest)+1
            need(states[:idx]==["STEP_PASS"]*idx and states[idx+1:]==["NOT_RUN"]*(2-idx))
            if disposition=="LIMIT_OBSERVED":
                exact(a,status="LIMIT_OBSERVED")
                need(states[idx] in ("DROPPED_OFFERS","SLO_NOT_MET"))
            else:
                exact(a,status="INCOMPLETE")
                need(states[idx]=="HTTP_OR_TRANSPORT_FAILURE")
                exact(timed["post_limit_verification"],status="OBSERVED_AVAILABILITY_FAILURE",step_state="STEP_PASS")
        steps=[]
        for s in a["steps"]:
            item={"rate":s["rate"],"state":s["state"]}
            if s["state"]!="NOT_RUN":
                m=s["measurement"]
                need(all(type(m[k]) is int and m[k]>=0 for k in ("valid","invalid","dropped")))
                need(m["valid"]+m["invalid"]+m["dropped"] in (s["rate"]*10,s["rate"]*10+1))
                item.update({k:m[k] for k in ("valid","invalid","dropped")})
                if s["state"]=="STEP_PASS":
                    need(m["invalid"]==m["dropped"]==0 and finite(m["p95_ms"]) and m["p95_ms"]<=20)
                item["failure_counts"]=read_bench.validate_failures(m,required=True)
                digest(m["receipt_sha256"]);digest(m["summary_sha256"])
            steps.append(item)
        return {"state":disposition,"strict_status":a["status"],"highest_passing_tested_rate":highest,"steps":steps}
    def b08():
        a=f["repeated_storage"]
        passed(a,platform)
        exact(a,uploads=3,verified_downloads=3,deletes=3,cleanup_rounds=3,uploaded_bytes=196608,verified_download_bytes=196608)
        for row in rounds(a,3):
            storage_repeat.validate(platform,row["receipt"])
        return {"state":"DIAGNOSTIC_PASS","rounds":3,"bytes":196608}
    results={k:stage(fn) for k,fn in (("B01",b01),("B02",b02),("B03",b03),("B04",b04),("B05",b05),("B07",b07),("B08",b08))}
    results["B06"]={"state":"NOT_MEASURED_NATIVE_STACK"}
    return results


def identity():
    sha=os.environ["GITHUB_SHA"]
    run=os.environ["GITHUB_RUN_ID"]
    attempt=os.environ["GITHUB_RUN_ATTEMPT"]
    need(re.fullmatch("[0-9a-f]{40}",sha) and run.isdecimal() and attempt.isdecimal())
    return {"revision":sha,"run_id":run,"run_attempt":attempt}


def capture(platform,inputs,out):
    need(set(inputs)==set(KEYS[platform]))
    data={};hashes={}
    for k,p in inputs.items():
        if p.is_file() and not p.is_symlink():
            raw=p.read_bytes()
            need(len(raw)<=4*1024*1024)
            hashes[k]=hashlib.sha256(raw).hexdigest()
            try:
                data[k]=json.loads(raw)
            except (ValueError,TypeError):
                pass
    status=os.environ.get("PRIOR_JOB_STATUS","unknown")
    need(status in ("success","failure","cancelled","unknown"))
    evidence={"schema":1,"platform":platform,"identity":identity(),"job_status":status,
              "input_sha256":hashes,"ranked_ready":False,"scenarios":summary(platform,data)}
    out.write_text(json.dumps(evidence,indent=2,allow_nan=False)+"\n")


def combine(root,out):
    expected=identity()
    jobs=json.loads(os.environ["JOB_RESULTS"])
    need(set(jobs)==set(SOURCES))
    out.mkdir(mode=0o700,exist_ok=False)
    entries=[]; complete=True
    for p in SOURCES:
        e=None
        identity_verified=False
        path=root/("phase02-"+p)/("phase02-"+p+".json")
        try:
            raw=path.read_bytes()
            e=json.loads(raw)
            exact(e,schema=1,platform=p,ranked_ready=False)
            need(e["identity"]==expected and e["job_status"]=="success" and jobs[p]["result"]=="success")
            need(set(e["input_sha256"])==set(KEYS[p]))
            for v in e["input_sha256"].values():digest(v)
            identity_verified=True
            sc=e["scenarios"]
            need(set(sc)==({"B06"} if p=="resources" else set(SCENARIOS)))
            for k,v in sc.items():
                state=v["state"]
                allowed=("ENGINE_DIAGNOSTIC_ONLY",) if p=="resources" else ("NOT_MEASURED_NATIVE_STACK",) if k=="B06" else ("NOT_EQUIVALENT",) if p=="appwrite" and k in ("B01","B02") else ("DIAGNOSTIC_PASS","LIMIT_OBSERVED","OBSERVED_AVAILABILITY_FAILURE") if k=="B07" else ("DIAGNOSTIC_PASS",)
                need(state in allowed)
            entries.append(dict(e,admission="ACCEPTED",envelope_sha256=hashlib.sha256(raw).hexdigest()))
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            complete=False
            # Keep partial envelope for diagnosis without treating it as admitted.
            entries.append({"platform":p,"job_result":jobs[p].get("result"),"state":"INCOMPLETE",
                            "admission":"PARTIAL" if identity_verified else "REJECTED",
                            "partial_scenarios":e.get("scenarios",{}) if identity_verified else {}})
    result={"schema":1,"kind":"UNIFIED_PHASE02_DIAGNOSTIC_REPORT","identity":expected,"ranked_ready":False,
            "status":"DIAGNOSTIC_EVIDENCE_COMPLETE" if complete else "INCOMPLETE",
            "phase02_owner_review":"REQUIRED","competitive_execution":"NOT_RUN","entries":entries,
            "limitations":["independent hosted CI runners, not matched resources or same physical SUT",
                           "Supabase direct REST subset; Appwrite write non-equivalence and 200 vs 4000 posts",
                           "B06 protocol-double resource engine only; native aligned resource admission pending",
                           "no rankings, saturation extrapolation or production qualification"]}
    (out/"report.json").write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
    with (out/"coverage.csv").open("x",newline="") as f:
        w=csv.writer(f);w.writerow(("platform","scenario","state","admission"))
        for e in entries:
            for k in (("B06",) if e["platform"]=="resources" else SCENARIOS):
                v=e.get("scenarios",e.get("partial_scenarios",{})).get(k,{})
                w.writerow((e["platform"],k,v.get("state","INCOMPLETE"),e["admission"]))
    print(json.dumps({"status":result["status"],"ranked_ready":False,
                      "coverage":{e["platform"]:{"admission":e["admission"],
                                  "scenarios":{k:v["state"] for k,v in
                                   e.get("scenarios",e.get("partial_scenarios",{})).items()}}
                                  for e in entries}},sort_keys=True))
    return 0 if complete else 1


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    c=sub.add_parser("capture");c.add_argument("--platform",choices=SOURCES,required=True)
    c.add_argument("--input",action="append",required=True);c.add_argument("--out",type=Path,required=True)
    b=sub.add_parser("combine");b.add_argument("--inputs",type=Path,required=True);b.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    try:
        if a.command=="capture":
            pairs=[s.split("=",1) for s in a.input]
            inputs={k:Path(v) for k,v in pairs}
            need(len(inputs)==len(pairs))
            capture(a.platform,inputs,a.out)
            return 0
        return combine(a.inputs,a.out)
    except (ValueError,OSError,KeyError,TypeError,AttributeError):
        print("Phase 02 evidence invalid or missing; no ranking.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
