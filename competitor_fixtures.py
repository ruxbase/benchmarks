#!/usr/bin/env python3
"""Offline canonical Appwrite row payloads and TrailBase SQLite import script."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

import dataset

TABLES = dataset.TABLES
ROOT = Path(__file__).resolve().parent


def private_file(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="\n")


def canonical_users(manifest):
    return list(dataset.rows("users", manifest["post_count"], manifest["seed"]))


def user_map(manifest, mapping, platform):
    pattern = r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,35}" if platform == "appwrite" else r"[0-9a-f]{32}"
    expected = {r["id"] for r in canonical_users(manifest)}
    if not isinstance(mapping, dict) or set(mapping) != expected:
        raise ValueError("map must cover every canonical user")
    if any(not isinstance(v, str) or not re.fullmatch(pattern, v) for v in mapping.values()):
        raise ValueError("invalid native identity")
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("native identity reused")
    if platform == "trailbase" and "0"*32 in mapping.values():
        raise ValueError("zero auth identity")
    return mapping


def appwrite_rows(table, manifest, mapping):
    memberships = {}
    for u in canonical_users(manifest):
        memberships.setdefault(u["tenant_id"], []).append(mapping[u["id"]])
    for row in dataset.rows(table, manifest["post_count"], manifest["seed"]):
        if table == "users":
            readers = [mapping[row["id"]]]
        else:
            readers = memberships[row["id"] if table == "tenants" else row["tenant_id"]]
        # Row ACLs only. Deliberately read-only until mutation/ACL escalation probes pass.
        yield {"rowId": row["id"], "data": {k: v for k, v in row.items() if k != "id"},
               "permissions": [f'read("user:{u}")' for u in readers]}


def appwrite_export(directory, manifest, mapping):
    for table in TABLES:
        with private_file(directory / f"{table}.jsonl") as out:
            for row in appwrite_rows(table, manifest, mapping):
                out.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")
    with private_file(directory / "table-contract.json") as out:
        json.dump({"database_id": "bench", "row_security": True, "table_permissions": [],
                   "tables": {t: {"id": "bench_"+t, "fields": {
                       k: ("boolean" if type(v) is bool else "integer" if type(v) is int else "string")
                       for k,v in next(dataset.rows(t, manifest["post_count"], manifest["seed"])).items() if k != "id"}}
                       for t in TABLES},
                   "indexes": {"bench_posts": ["tenant_id", "n"]},
                   "limitations": ["logical text references; native relationships not implemented",
                                   "no ordinary user writes", "API provisioning not executed"]}, out, indent=2)


def sql_value(v):
    if type(v) is bool:
        return "1" if v else "0"
    if type(v) is int:
        return str(v)
    if isinstance(v, bytes):
        return "X'" + v.hex() + "'"
    if isinstance(v, str):
        return "'" + v.replace("'", "''") + "'"
    raise ValueError("invalid fixture value")


def trailbase_rules(table):
    """Pinned TrailBase ACL: ordinary tenant reads, only owner content updates."""
    if table not in TABLES or table=="users":
        raise ValueError("private or unknown Record API")
    col="logical_id" if table=="tenants" else "tenant_id"
    read=f"_ROW_.{col} = (SELECT tenant_id FROM bench_users WHERE auth_id = _USER_.id)"
    if table!="posts":
        return read,None
    # In the native query, _REQ_FIELDS_ identifies explicitly supplied fields.
    # Reject any identity/reference field even when the proposed value is unchanged.
    update=read+" AND _ROW_.author_id = (SELECT logical_id FROM bench_users WHERE auth_id = _USER_.id)"
    for field in ("id","logical_id","tenant_id","author_id","category_id"):
        update+=" AND NOT ('"+field+"' IN _REQ_FIELDS_)"
    return read,update


def trailbase_export(directory, manifest, mapping):
    schema = (ROOT / "platforms/trailbase/schema.sql").read_text()
    with private_file(directory / "seed.sql") as out:
        out.write("PRAGMA foreign_keys=ON;\nBEGIN IMMEDIATE;\n" + schema + "\n")
        for table in TABLES:
            for i,row in enumerate(dataset.rows(table, manifest["post_count"], manifest["seed"]),1):
                values = {"id": i, "logical_id": row["id"], **{k:v for k,v in row.items() if k!="id"}}
                if table == "users":
                    values["auth_id"] = bytes.fromhex(mapping[row["id"]])
                out.write(f"INSERT INTO bench_{table} ({','.join(values)}) VALUES ({','.join(sql_value(v) for v in values.values())});\n")
        # Failing CHECK aborts the import; the caller must stop and roll back.
        out.write("CREATE TEMP TABLE bench_assert (ok INTEGER CHECK(ok=1));\n")
        out.write("INSERT INTO bench_assert SELECT NOT EXISTS(SELECT 1 FROM bench_users b JOIN _user a ON a.id=b.auth_id WHERE a.email IS NOT b.email OR a.admin<>0);\n")
        for table in TABLES:
            out.write(f"INSERT INTO bench_assert SELECT count(*)={manifest['tables'][table]['rows']} FROM bench_{table};\n")
        out.write("DROP TABLE bench_assert;\nCOMMIT;\n")
    with private_file(directory / "record-apis.textproto") as out:
        out.write("# Merge these tenant read / owner content update entries into the fresh config; not a complete config.\n")
        for table in TABLES:
            # Keep the private auth mapping table off the Record API entirely.
            if table == "users":
                continue
            predicate,update=trailbase_rules(table)
            out.write(f'record_apis {{\n name: "bench_{table}"\n table_name: "bench_{table}"\n acl_authenticated: READ\n read_access_rule: "{predicate}"\n')
            if update is not None:
                out.write(f' acl_authenticated: UPDATE\n update_access_rule: "{update}"\n enable_subscriptions: true\n')
            out.write("}\n")


def export(platform, fixture, mapping_path, out, confirmed=False):
    if not confirmed or platform not in ("appwrite","trailbase"):
        raise ValueError("explicit disposable confirmation and supported platform required")
    manifest = dataset.verify(fixture)
    if manifest["profile"] not in ("small","medium"):
        raise ValueError("only small and medium supported")
    mapping = user_map(manifest, json.loads(Path(mapping_path).read_text()), platform)
    out = Path(out)
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    if platform == "appwrite":
        appwrite_export(out, manifest, mapping)
    else:
        trailbase_export(out, manifest, mapping)
    digests = {}
    for p in sorted(out.iterdir()):
        h = hashlib.sha256()
        with p.open("rb") as f:
            for block in iter(lambda: f.read(65536), b""):
                h.update(block)
        digests[p.name] = h.hexdigest()
    receipt = {"status": "EXPORTED_NOT_DEPLOYED", "platform": platform, "rows": manifest["total_rows"],
               "fixture": manifest, "files_sha256": digests, "ranked_ready": False}
    with private_file(out / "receipt.json") as f:
        json.dump(receipt, f, indent=2)
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--platform", choices=("appwrite","trailbase"), required=True)
    p.add_argument("--dataset", required=True)
    p.add_argument("--auth-map", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--confirm-disposable", action="store_true")
    a = p.parse_args()
    try:
        print(json.dumps(export(a.platform,a.dataset,a.auth_map,a.out,a.confirm_disposable),indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"Fixture export failed: {type(exc).__name__}",file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
