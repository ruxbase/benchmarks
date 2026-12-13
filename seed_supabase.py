#!/usr/bin/env python3
"""Export verified synthetic fixtures as an atomic psql script; no network calls."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

import dataset

ROOT = Path(__file__).resolve().parent
COLUMNS = {
    "tenants": ("id", "name"),
    "users": ("id", "tenant_id", "username", "email", "auth_id"),
    "categories": ("id", "tenant_id", "name"),
    "posts": ("id", "tenant_id", "author_id", "category_id", "title", "body", "n", "published"),
    "comments": ("id", "tenant_id", "post_id", "author_id", "body"),
}


def auth_mapping(manifest, mapping):
    expected = {r["id"] for r in dataset.rows("users", manifest["post_count"], manifest["seed"])}
    if not isinstance(mapping, dict) or set(mapping) != expected:
        raise ValueError("auth map must cover exactly all canonical users")
    normalized = {}
    for key, value in mapping.items():
        if not isinstance(value, str):
            raise ValueError("invalid native auth UUID")
        parsed = uuid.UUID(value)
        if str(parsed) != value or parsed.int == 0:
            raise ValueError("auth UUID must be canonical and nonzero")
        normalized[key] = value
    if len(set(normalized.values())) != len(expected):
        raise ValueError("duplicate auth UUID")
    return normalized


def export_sql(directory, mapping_file, output, confirmed=False):
    if not confirmed:
        raise ValueError("explicit disposable confirmation required")
    manifest = dataset.verify(directory)
    if manifest["profile"] not in ("small", "medium"):
        raise ValueError("only bounded small/medium diagnostic fixtures supported")
    mapping = auth_mapping(manifest, json.loads(Path(mapping_file).read_text()))
    schema = (ROOT / "platforms/supabase/schema.sql").read_text()
    output = Path(output)
    # Exclusive creation; never overwrite an existing artifact.
    with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="") as out:
        out.write("\\set ON_ERROR_STOP on\nBEGIN;\nSET LOCAL statement_timeout = '120s';\n")
        out.write(schema + "\n")
        writer = csv.writer(out, lineterminator="\n")
        for table in dataset.TABLES:
            columns = COLUMNS[table]
            out.write(f"COPY public.bench_{table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT csv);\n")
            for original in dataset.rows(table, manifest["post_count"], manifest["seed"]):
                row = dict(original)
                if table == "users":
                    row["auth_id"] = mapping[row["id"]]
                writer.writerow([row[k] for k in columns])
            out.write("\\.\n")
        # Verify exact auth identity mapping by email, not merely UUID existence.
        out.write("DO $$ BEGIN\n"
                  "IF EXISTS (SELECT 1 FROM public.bench_users b JOIN auth.users a ON a.id=b.auth_id "
                  "WHERE a.email IS DISTINCT FROM b.email) THEN RAISE EXCEPTION 'auth email mismatch'; END IF;\n")
        for table in dataset.TABLES:
            count = manifest["tables"][table]["rows"]
            out.write(f"IF (SELECT count(*) FROM public.bench_{table}) <> {count} THEN RAISE EXCEPTION 'fixture count mismatch'; END IF;\n")
        out.write("END $$;\nCOMMIT;\nNOTIFY pgrst, 'reload schema';\n")
    h = hashlib.sha256()
    with output.open("rb") as fp:
        for block in iter(lambda: fp.read(65536), b""):
            h.update(block)
    return {"status": "SQL_EXPORTED_NOT_EXECUTED", "ranked_ready": False,
            "rows": manifest["total_rows"], "sql_sha256": h.hexdigest()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", required=True)
    p.add_argument("--auth-map", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--confirm-disposable", action="store_true")
    a = p.parse_args()
    try:
        print(json.dumps(export_sql(a.dataset, a.auth_map, a.out, a.confirm_disposable), indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"Fixture export failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
