#!/usr/bin/env python3
"""Create and verify a separate raw PostgreSQL point-read reference fixture."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import sys

import dataset

FIELDS = ("id","tenant_id","author_id","category_id","title","body","n","published")


def export_sql(directory, output, confirmed=False):
    if not confirmed:
        raise ValueError("disposable confirmation required")
    manifest = dataset.verify(directory)
    if manifest["profile"] not in ("small","medium"):
        raise ValueError("bounded small/medium fixtures only")
    with os.fdopen(os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w",encoding="utf-8",newline="") as f:
        f.write("\\set ON_ERROR_STOP on\nBEGIN;\nSET LOCAL statement_timeout='120s';\n"
                "CREATE TABLE bench_reference_posts(id text PRIMARY KEY,tenant_id text NOT NULL,author_id text NOT NULL,category_id text NOT NULL,title text NOT NULL,body text NOT NULL,n integer NOT NULL,published boolean NOT NULL);\n"
                "CREATE INDEX idx_bench_reference_posts_tenant_n ON bench_reference_posts(tenant_id,n);\n"
                "COPY bench_reference_posts ("+",".join(FIELDS)+") FROM STDIN WITH (FORMAT csv);\n")
        w=csv.writer(f,lineterminator="\n")
        for row in dataset.rows("posts",manifest["post_count"],manifest["seed"]):
            w.writerow([row[k] for k in FIELDS])
        f.write("\\.\nDO $$ BEGIN IF (SELECT count(*) FROM bench_reference_posts) <> "+str(manifest["post_count"])+" THEN RAISE EXCEPTION 'reference fixture count mismatch'; END IF; END $$;\nCOMMIT;\nANALYZE bench_reference_posts;\n")
    h=hashlib.sha256()
    with open(output,"rb") as f:
        for block in iter(lambda:f.read(65536),b""):
            h.update(block)
    return {"status":"EXPORTED_NOT_EXECUTED","kind":"SQL_ENGINE_REFERENCE_ONLY",
            "rows":manifest["post_count"],"sql_sha256":h.hexdigest(),"ranked_ready":False}


def verify_csv(directory, filename):
    manifest=dataset.verify(directory)
    expected=dataset.rows("posts",manifest["post_count"],manifest["seed"])
    count=0
    with open(filename,encoding="utf-8",newline="") as f:
        for actual in csv.reader(f):
            row=next(expected,None)
            if row is None:
                raise ValueError("extra row")
            want=[("t" if row[k] else "f") if type(row[k]) is bool else str(row[k]) for k in FIELDS]
            if actual!=want:
                raise ValueError("persisted reference value mismatch")
            count+=1
    if next(expected,None) is not None or count!=manifest["post_count"]:
        raise ValueError("missing rows")
    return {"status":"REFERENCE_POSTS_VERIFIED","rows":count,"ranked_ready":False}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    s=p.add_subparsers(dest="cmd",required=True)
    e=s.add_parser("export")
    e.add_argument("--dataset",required=True)
    e.add_argument("--out",required=True)
    e.add_argument("--confirm-disposable",action="store_true")
    v=s.add_parser("verify-csv")
    v.add_argument("--dataset",required=True)
    v.add_argument("--csv",required=True)
    a=p.parse_args()
    try:
        result=export_sql(a.dataset,a.out,a.confirm_disposable) if a.cmd=="export" else verify_csv(a.dataset,a.csv)
        print(json.dumps(result,indent=2))
        return 0
    except (ValueError,OSError,KeyError,TypeError,csv.Error):
        print("Reference fixture validation failed.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
