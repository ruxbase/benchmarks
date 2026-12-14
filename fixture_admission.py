#!/usr/bin/env python3
"""Phase 04A: verify operator-exported canonical scan content, never grant admission.

No database connection, no privileges, no claim that a submitted export was
actually read from a runtime. Independent provenance review remains mandatory.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

import dataset

ROOT=Path(__file__).resolve().parent
PLATFORMS=("ruxbase","supabase","appwrite","trailbase")
COUNTS={"tenants":100,"users":200,"categories":400,"posts":100000,"comments":100000}


def require(ok,reason):
    if not ok: raise ValueError(reason)


def scope(manifest):
    require(set(manifest)=={"schema","profile","seed","post_count","tenants","format","tables","total_rows"}
            and manifest["schema"]==1 and manifest["profile"]=="medium"
            and type(manifest["seed"]) is int and manifest["seed"]==42
            and manifest["post_count"]==100000 and manifest["tenants"]==100
            and manifest["format"]=="canonical-jsonl" and manifest["total_rows"]==200700
            and set(manifest["tables"])==set(COUNTS),"competitive fixture scope mismatch")
    for table,n in COUNTS.items():
        value=manifest["tables"][table]
        require(set(value)=={"rows","sha256"} and type(value["rows"]) is int and value["rows"]==n
                and re.fullmatch(r"[a-f0-9]{64}",value["sha256"]),"fixture table identity mismatch")


def fixture(directory):
    manifest=dataset.verify(directory)
    scope(manifest)
    return manifest


def verify_scan(directory,manifest):
    """Strict canonical JSONL, in logical-ID order, no native metadata/secrets."""
    root=Path(directory)
    require(root.is_dir() and not root.is_symlink(),"regular scan directory required")
    names={t+".jsonl" for t in dataset.TABLES}
    require({p.name for p in root.iterdir()}==names,"scan files mismatch")
    observed={}
    for table in dataset.TABLES:
        path=root/(table+".jsonl")
        require(path.is_file() and not path.is_symlink(),"regular scan file required")
        h=hashlib.sha256()
        count=0
        with path.open("rb") as raw:
            for row in dataset.rows(table,manifest["post_count"],manifest["seed"]):
                expected=dataset.encoded(row)
                line=raw.readline(len(expected)+1)
                require(line==expected,"canonical scan content mismatch: "+table)
                h.update(line)
                count+=1
            require(not raw.read(1),"extra scan rows: "+table)
        observed[table]={"rows":count,"sha256":h.hexdigest()}
        require(observed[table]==manifest["tables"][table],"scan manifest mismatch")
    return observed


def observe(platform,directory,manifest):
    require(platform in PLATFORMS,"unknown platform")
    scope(manifest)
    return {"schema":1,"kind":"CANONICAL_SCAN_CONTENT_REVIEW_REQUIRED","status":"CONTENT_MATCH_REVIEW_REQUIRED",
            "ranked_ready":False,"platform":platform,"fixture":manifest,
            "observed_tables":verify_scan(directory,manifest),"provenance":"OPERATOR_EXPORT_NOT_AUTHENTICATED"}


def compare(manifest,receipts):
    scope(manifest)
    require(set(receipts)==set(PLATFORMS),"all four platform receipts required")
    for platform,r in receipts.items():
        require(set(r)=={"schema","kind","status","ranked_ready","platform","fixture","observed_tables","provenance"}
                and r["schema"]==1 and r["kind"]=="CANONICAL_SCAN_CONTENT_REVIEW_REQUIRED"
                and r["status"]=="CONTENT_MATCH_REVIEW_REQUIRED" and r["ranked_ready"] is False
                and r["platform"]==platform and r["fixture"]==manifest
                and r["observed_tables"]==manifest["tables"]
                and r["provenance"]=="OPERATOR_EXPORT_NOT_AUTHENTICATED","inconsistent scan receipt")
    return {"schema":1,"kind":"COMPETITIVE_FIXTURE_CONTENT_COMPARISON",
            "status":"FOUR_SCAN_CONTENT_MATCH_REVIEW_REQUIRED","ranked_ready":False,
            "fixture":manifest,"platforms":list(PLATFORMS),"runtime_origin":"NOT_ESTABLISHED",
            "auth_mapping_acl_index_cache_review":"REQUIRED","independent_review":"REQUIRED",
            "competitive_admission":"HOLD"}


def read_receipt(path):
    p=Path(path)
    require(p.is_file() and not p.is_symlink(),"regular receipt required")
    with p.open("rb") as f:
        raw=f.read(65537)
    require(len(raw)<=65536,"oversized scan receipt")
    return json.loads(raw),hashlib.sha256(raw).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="mode",required=True)
    for mode in ("scan","compare"):
        cmd=sub.add_parser(mode)
        cmd.add_argument("--fixture",required=True)
        cmd.add_argument("--out",required=True)
        if mode=="scan":
            cmd.add_argument("--platform",choices=PLATFORMS,required=True)
            cmd.add_argument("--scan",required=True)
        else:
            for platform in PLATFORMS: cmd.add_argument("--"+platform,required=True)
    a=p.parse_args()
    try:
        output=Path(a.out).resolve()
        require(not output.is_relative_to(ROOT),"evidence output outside checkout required")
        m=fixture(a.fixture)
        if a.mode=="scan":
            result=observe(a.platform,a.scan,m)
        else:
            items={k:read_receipt(getattr(a,k)) for k in PLATFORMS}
            result=compare(m,{k:v[0] for k,v in items.items()})
            result["input_receipt_sha256"]={k:v[1] for k,v in items.items()}
        with os.fdopen(os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
            json.dump(result,f,indent=2,allow_nan=False)
        print(json.dumps(result,indent=2,allow_nan=False))
        return 0
    except (ValueError,OSError,KeyError,TypeError,AttributeError) as exc:
        print("Fixture content review refused: "+type(exc).__name__,file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
