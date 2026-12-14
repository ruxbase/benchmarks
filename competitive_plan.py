#!/usr/bin/env python3
"""Compile the four-stack competitive execution contract. No runtime launch."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import bench

PLATFORMS=bench.RANKED
SCENARIOS=("B01","B02","B03","B04","B05","B06","B07","B08")
BUDGET_KEYS={"B01":"crud","B02":"mixed","B03":"queries","B04":"auth","B05":"realtime",
             "B07":"stress","B08":"storage"}
EXPECTED={"crud":240,"mixed":180,"queries":180,"auth":120,"realtime":240,"stress":240,"storage":120}
EXCLUSIONS={("appwrite","B01"):"CLIENT_CONTROLLED_CREATE_FIELDS_AND_ACL",
            ("appwrite","B02"):"MUTABLE_IMMUTABLE_FIELDS_OR_ACL",
            ("appwrite","B05"):"SCOPED_SETUP_KEY_PRODUCER"}
CAP=7200


def need(ok,msg):
    if not ok: raise ValueError(msg)


def compile_plan(order=None):
    order=list(PLATFORMS if order is None else order)
    need(len(order)==4 and set(order)==set(PLATFORMS),"all four unique platforms required")
    profile=bench.plan("competitive",order)
    need(profile["budgets"]==EXPECTED and profile["cap_seconds"]==CAP
         and profile["total_seconds"]==5280 and profile["dataset_rows"]==100000,"approved budget drift")
    rows=[]
    for platform in order:
        for s in SCENARIOS:
            excluded=EXCLUSIONS.get((platform,s))
            cohort={"B01":"native_crud","B02":"full_record_update","B03":"canonical_query",
                    "B04":"ordinary_login_workflow","B05":"native_live_fanout",
                    "B06":"whole_stack_resources","B07":"finite_arrival_read","B08":"protected_file"}[s]
            if s=="B02" and platform=="trailbase": cohort="empty_ack_plus_readback"
            if s=="B05" and platform=="ruxbase": cohort="same_user_two_connections"
            if s=="B08": cohort={"ruxbase":"record_protected_file","supabase":"tenant_binary",
                                "appwrite":"owner_only_binary","trailbase":"tenant_base64"}[platform]
            disposition=("NOT_EQUIVALENT" if excluded else "BLOCKED_TIMED_CRUD" if s=="B01"
                         else "CONCURRENT_REQUIRED" if s=="B06" else "BLOCKED_INDEPENDENT_STORAGE"
                         if s=="B08" else "REVIEW_REQUIRED")
            rows.append({"platform":platform,"scenario":s,"budget_seconds":EXPECTED[BUDGET_KEYS[s]] if s in BUDGET_KEYS else 0,
                         "state":"NOT_EQUIVALENT" if excluded else "NOT_RUN","disposition":disposition,
                         "reason":excluded or ("TIMED_CRUD_NOT_ESTABLISHED" if s=="B01" else
                           "INDEPENDENT_STORAGE_WITNESS_REQUIRED" if s=="B08" else "ADMISSION_AND_REVIEW_REQUIRED"),
                         "cohort":cohort,"minimum_core_repetitions":3 if s in ("B01","B02","B03","B07") else None,
                         "resources_required":True})
    workload=sum(s["budget_seconds"] for s in rows)
    need(workload==5280 and workload<CAP,"invalid campaign budget")
    return {"schema":1,"kind":"COMPETITIVE_CAMPAIGN_PLAN","status":"PLAN_ONLY_HOLD","ranked_ready":False,
            "platform_order":order,"cap_seconds":CAP,"workload_seconds":workload,"overhead_seconds":CAP-workload,
            "fixture":{"profile":"medium","seed":42,"posts":100000,"total_rows":200700},
            "setup_separately_reported":True,"single_active_stack_required":True,"stages":rows,
            "excluded_budget_not_reallocated":True,"execution":"DISABLED",
            "required_gates":["E01_INDEPENDENT_REVIEW_AND_OWNER","E02_TWO_HOST_ADMISSION",
                              "E03_CONTINUOUS_ENVELOPE","E04_LIVE_FIXTURE_SCAN",
                              "E05_REMOTE_RUNNER","E06_APPROVED_COHORTS_AND_SLOS"],
            "reference":"postgresql_separate"}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--order",type=lambda x:x.split(","))
    p.add_argument("--out",required=True)
    args=p.parse_args()
    try:
        out=Path(args.out).resolve()
        need(not out.is_relative_to(bench.ROOT),"output outside checkout required")
        result=compile_plan(args.order)
        result["profile_sha256"]=hashlib.sha256((bench.ROOT/"configs/profiles.json").read_bytes()).hexdigest()
        with os.fdopen(os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
            json.dump(result,f,indent=2,allow_nan=False)
        return 0
    except (ValueError,OSError,KeyError,TypeError):
        print("Competitive plan refused; no workload executed.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
