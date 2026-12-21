"""Native persisted-content scan of the Ruxbase bench tables (read-only).

The scan reads the canonical columns of each public.bench_* table through the
deployment's own PostgreSQL container and compares the canonical rows with the
manifest digests (live_fixture_scan.verify_rows enforces the row content).

Auth association: this engine stores bench users in public.bench_users (an auth
collection with email/username/tenant_id; no auth_id column and no auth.users
table). Ordinary-user authorization is therefore evidenced by the seed probes,
not by an auth-table join.

Queries are sent over stdin to psql inside the container, never interpolated
into a shell command.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import dataset
import live_fixture_scan as scan


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def table_query(table, columns):
    column_list = ",".join(columns)
    return ("SELECT row_to_json(q) FROM (SELECT " + column_list +
            " FROM public.bench_" + table + " ORDER BY id) q;")


def canonical_columns(table):
    return list(next(dataset.rows(table, 1, 42)))


def scan_tables(sql, manifest):
    """Return {table: {rows, sha256}} for every canonical table; raises on any mismatch."""
    result = {}
    for table in dataset.TABLES:
        lines = sql(table_query(table, canonical_columns(table))).splitlines()
        result[table] = scan.verify_rows(table, manifest, (json.loads(line) for line in lines))
    return result


def compose_container(deployment, service):
    out = subprocess.run(["docker", "compose", "-f", "compose.json", "ps", "-q", service],
                         cwd=deployment, check=True, capture_output=True, text=True, timeout=30).stdout.strip()
    need(len(out.splitlines()) == 1, "expected exactly one " + service + " container")
    return out


def psql_stdin(container):
    """Return a function that runs one read-only query through psql on the container."""
    def run(query):
        proc = subprocess.run(
            ["docker", "exec", "-i", container, "sh", "-c",
             'psql -X -q -t -A -v ON_ERROR_STOP=1 -c "SET default_transaction_read_only = on" '
             '-f - -U "$POSTGRES_USER" -d "$POSTGRES_DB"'],
            input=query, capture_output=True, text=True, timeout=600)
        need(proc.returncode == 0, "native scan query failed")
        return proc.stdout
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployment", required=True)
    parser.add_argument("--dataset", required=True, help="verified fixture directory (dataset.verify)")
    parser.add_argument("--out", required=True, help="new file outside source checkouts")
    args = parser.parse_args()
    try:
        manifest = dataset.verify(args.dataset)
        container = compose_container(Path(args.deployment), "postgres")
        tables = scan_tables(psql_stdin(container), manifest)
        out = Path(args.out)
        need(not out.exists(), "output must be a new file")
        with open(out, "x") as handle:
            json.dump({"tables": tables, "manifest_tables": manifest["tables"]}, handle, indent=2)
        print(json.dumps({"status": "NATIVE_SCAN_MATCHED", "rows": {t: v["rows"] for t, v in tables.items()}}, indent=2))
        return 0
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        print(f"Native fixture scan failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
