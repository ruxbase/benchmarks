#!/usr/bin/env python3
"""Phase 03D.1: reconcile historical diagnostic coverage against explicit blockers.

This is a negative admission ledger, not a certification or a workload runner.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import sys

import phase02

ROOT=Path(__file__).resolve().parent
CONFIG=ROOT/"configs/workload-equivalence.json"
PLATFORMS=phase02.PLATFORMS
SCENARIOS=phase02.SCENARIOS
KNOWN_COMMON={
    "B01":["STRICT_POLICY_PARITY_REVIEW_REQUIRED","TIMED_CRUD_NOT_ESTABLISHED","MATCHED_FIXTURE_NOT_ESTABLISHED"],
    "B02":["STRICT_POLICY_PARITY_REVIEW_REQUIRED","MATCHED_FIXTURE_NOT_ESTABLISHED","COMPETITIVE_MIX_TRIALS_NOT_RUN"],
    "B03":["MATCHED_FIXTURE_NOT_ESTABLISHED","QUERY_INDEX_PLAN_REVIEW_REQUIRED","TIMED_RELATION_EQUIVALENCE_NOT_ESTABLISHED"],
    "B04":["MATCHED_FIXTURE_NOT_ESTABLISHED","AUTH_WORKFLOW_COST_REVIEW_REQUIRED","COMPETITIVE_AUTH_TRIALS_NOT_RUN"],
    "B05":["MATCHED_FIXTURE_NOT_ESTABLISHED","REALTIME_TIMING_CONTRACT_REVIEW_REQUIRED","COMPETITIVE_FANOUT_TRIALS_NOT_RUN"],
    "B06":["ALIGNED_NATIVE_RESOURCE_MEASUREMENT_NOT_RUN","VPS_RESOURCE_ADMISSION_NOT_RUN"],
    "B07":["MATCHED_FIXTURE_NOT_ESTABLISHED","GENERATOR_ADMISSION_NOT_RUN","COMPETITIVE_RATE_TRIALS_NOT_RUN"],
    "B08":["MATCHED_FIXTURE_NOT_ESTABLISHED","STORAGE_POLICY_AND_PAYLOAD_REVIEW_REQUIRED","COMPETITIVE_STORAGE_TRIALS_NOT_RUN"],
}
KNOWN_SPECIFIC={
    "ruxbase": {},
    "supabase": {
        "B01": [
            "FULL_GATEWAY_CRUD_PARITY_NOT_ESTABLISHED"
        ],
        "B02": [
            "FULL_GATEWAY_MIXED_PARITY_NOT_ESTABLISHED"
        ],
        "B03": [
            "FULL_GATEWAY_RELATION_PARITY_NOT_ESTABLISHED"
        ],
        "B04": [
            "FULL_GATEWAY_AUTH_CONCURRENCY_PARITY_NOT_ESTABLISHED"
        ]
    },
    "appwrite": {
        "B01": [
            "CLIENT_CONTROLLED_CREATE_FIELDS_AND_ACL"
        ],
        "B02": [
            "MUTABLE_IMMUTABLE_FIELDS_OR_ACL"
        ],
        "B03": [
            "DIAGNOSTIC_FIXTURE_200_VS_4000"
        ],
        "B04": [
            "DIAGNOSTIC_FIXTURE_200_VS_4000"
        ],
        "B05": [
            "SCOPED_SETUP_KEY_PRODUCER"
        ],
        "B07": [
            "HISTORICAL_INVALID_EVIDENCE_AND_AVAILABILITY_FAILURE",
            "DIAGNOSTIC_FIXTURE_200_VS_4000"
        ],
        "B08": [
            "DIAGNOSTIC_FIXTURE_200_VS_4000"
        ]
    },
    "trailbase": {
        "B02": [
            "MUTATION_RESPONSE_MISMATCH"
        ]
    }
}
HISTORY={
    "candidate":"9f1634c48bd40e1107623a287ec34cd76a16b371",
    "run_id":"49243799115",
    "attempt_1":{"job_id":"151496527417","artifact_id":"16730932058",
                 "state":"INVALID_EVIDENCE","unvalidated_counts":{"valid":4101,"invalid":0,"dropped":901,"within_slo":2},
                 "nominal_offers":5000,"reported_offers":5002},
    "attempt_2":{"job_id":"151500825295","state":"OBSERVED_AVAILABILITY_FAILURE",
                 "strict_status":"INCOMPLETE","valid":1344,"invalid":2205,"dropped":1452,
                 "transport_timeout":1277,"http_5xx":928,"semantic_mismatch":0,
                 "highest_passing_tested_rate":100,"post_limit_probe":"STEP_PASS"},
    "shared_envelope":{"run_id":"49243799126","job_id":"151496526925","state":"LIMIT_OBSERVED",
                       "valid":4099,"invalid":0,"dropped":901,"highest_passing_tested_rate":100},
    "ranked_eligible":False
}


def require(ok,msg):
    if not ok: raise ValueError(msg)


def validate_contract(c):
    require(c["schema"]==1 and c["status"]=="PROPOSED_REVIEW_REQUIRED" and c["ranked_ready"] is False
            and c["platforms"]==list(PLATFORMS) and c["scenarios"]==list(SCENARIOS)
            and c["reference"]=="postgresql_separate" and c["competitive_cap_seconds"]==7200
            and c["competitive_fixture_posts"]==100000,"invalid equivalence scope")
    require(c["common_blockers"]==KNOWN_COMMON and c["platform_blockers"]==KNOWN_SPECIFIC,
            "blocker contract differs from reviewed diagnostic scope")


def load_contract():
    c=json.loads(CONFIG.read_text())
    validate_contract(c)
    return c


def validate_report(report):
    require(report["schema"]==1 and report["kind"]=="UNIFIED_PHASE02_DIAGNOSTIC_REPORT"
            and report["ranked_ready"] is False and report["status"]=="DIAGNOSTIC_EVIDENCE_COMPLETE"
            and report["competitive_execution"]=="NOT_RUN" and report["phase02_owner_review"]=="REQUIRED",
            "not complete diagnostic coverage")
    identity=report["identity"]
    require(set(identity)=={"revision","run_id","run_attempt"}
            and re.fullmatch(r"[a-f0-9]{40}",identity["revision"])
            and identity["run_id"].isdecimal() and identity["run_attempt"].isdecimal(),"invalid run identity")
    entries=report["entries"]
    require(len(entries)==5 and {x["platform"] for x in entries}==set(phase02.SOURCES),"incomplete source coverage")
    for entry in entries:
        platform=entry["platform"]
        require(entry["admission"]=="ACCEPTED" and entry["ranked_ready"] is False
                and entry["identity"]==identity and entry["job_status"]=="success",
                "mixed or nonaccepted diagnostic envelope")
        phase02.digest(entry["envelope_sha256"])
        require(set(entry["input_sha256"])==set(phase02.KEYS[platform]),"missing evidence hashes")
        for value in entry["input_sha256"].values(): phase02.digest(value)
        sc=entry["scenarios"]
        require(set(sc)==({"B06"} if platform=="resources" else set(SCENARIOS)),"incomplete scenarios")
        for scenario,row in sc.items():
            allowed=(("ENGINE_DIAGNOSTIC_ONLY",) if platform=="resources" else
                     ("NOT_MEASURED_NATIVE_STACK",) if scenario=="B06" else
                     ("NOT_EQUIVALENT",) if platform=="appwrite" and scenario in ("B01","B02") else
                     ("DIAGNOSTIC_PASS","LIMIT_OBSERVED","OBSERVED_AVAILABILITY_FAILURE") if scenario=="B07" else
                     ("DIAGNOSTIC_PASS",))
            require(row["state"] in allowed,"unexpected diagnostic state")
            if scenario=="B05":
                require(row["producer"]==("scoped_setup_key_diagnostic_only" if platform=="appwrite" else "ordinary_owner"),
                        "realtime producer mismatch")
    return {x["platform"]:x for x in entries}


def assess(contract,report):
    validate_contract(contract)
    entries=validate_report(report)
    cells=[]
    for platform in PLATFORMS:
        for scenario in SCENARIOS:
            row=entries[platform]["scenarios"][scenario]
            blockers=contract["common_blockers"][scenario]+contract["platform_blockers"][platform].get(scenario,[])
            disposition=("NOT_MEASURED" if scenario=="B06" else
                         "NOT_EQUIVALENT" if platform=="appwrite" and scenario in ("B01","B02","B05") else
                         "RESPONSE_CONTRACT_DIFFERS" if platform=="trailbase" and scenario=="B02" else
                         "DIAGNOSTIC_ONLY")
            cells.append({"platform":platform,"scenario":scenario,"observed_state":row["state"],
                          "disposition":disposition,"blockers":blockers,"ranked_eligible":False})
    return {"schema":1,"kind":"WORKLOAD_EQUIVALENCE_GAP_LEDGER","status":"EQUIVALENCE_GAPS_OPEN",
            "ranked_ready":False,"competitive_execution":"NOT_RUN","eligible_ranked_cells":0,
            "diagnostic_identity":report["identity"],"diagnostic_report_trust":"INPUT_REVIEW_REQUIRED",
            "owner_approval":"REQUIRED","independent_review":"REQUIRED","cells":cells,
            "historical_appwrite_b07":HISTORY}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--diagnostic-report",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    try:
        with a.diagnostic_report.open("rb") as f: raw=f.read(4*1024*1024+1)
        require(len(raw)<=4*1024*1024,"oversized diagnostic report")
        result=assess(load_contract(),json.loads(raw))
        result["diagnostic_report_sha256"]=hashlib.sha256(raw).hexdigest()
        result["contract_sha256"]=hashlib.sha256(CONFIG.read_bytes()).hexdigest()
        out=a.out.resolve()
        require(not out.is_relative_to(ROOT),"output must be outside checkout")
        out.mkdir(mode=0o700,exist_ok=False)
        (out/"equivalence.json").write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
        with (out/"equivalence.csv").open("x",newline="") as f:
            writer=csv.writer(f)
            writer.writerow(("platform","scenario","observed_state","disposition","blockers","ranked_eligible"))
            for c in result["cells"]:
                writer.writerow((c["platform"],c["scenario"],c["observed_state"],c["disposition"],
                                 ";".join(c["blockers"]),c["ranked_eligible"]))
        print(json.dumps({k:result[k] for k in ("status","ranked_ready","eligible_ranked_cells","competitive_execution")}))
        return 0  # Ledger produced, NOT competitive admission.
    except (ValueError,OSError,TypeError,KeyError,AttributeError):
        print("Equivalence evidence refused; no ranking.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
