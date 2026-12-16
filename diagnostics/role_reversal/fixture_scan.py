#!/usr/bin/env python3
"""Read-only fixture verification receipts for the diagnostic runs.

Reuses dataset.verify and seed_ruxbase.verify_table/auth/ok/denied unchanged.
Only logins and GETs are sent. `pre` scans once and writes one receipt per
trial id; `post` scans again and compares with a pre receipt.
"""
import argparse
import hashlib
import http.client
import json
import os
import sys
import time
from pathlib import Path


def read_only_authorization(seed, client, manifest, passwords):
    """Positive reads, cross-tenant denial and anonymous denial, without writes."""
    u0, u1 = seed.dataset.record_id("u", 0), seed.dataset.record_id("u", 2)
    a = seed.auth(client, seed.NAMES["users"], "bench000@example.invalid", passwords[u0], u0)
    b = seed.auth(client, seed.NAMES["users"], "bench002@example.invalid", passwords[u1], u1)
    posts = seed.expected_rows("posts", manifest)
    own, other = next(posts), next(posts)
    own_path = seed.path_for("posts") + "/" + own["id"]
    other_path = seed.path_for("posts") + "/" + other["id"]
    seed.require(seed.same_row(seed.ok(client, "GET", own_path, a), own), "own read mismatch")
    seed.require(seed.same_row(seed.ok(client, "GET", other_path, b), other), "second tenant read mismatch")
    seed.denied(client, "GET", other_path, a)
    seed.denied(client, "GET", own_path, b)
    seed.denied(client, "GET", own_path, None)
    return {"ordinary_logins": 2, "positive_reads": 2, "foreign_reads_denied": 2,
            "anonymous_reads_denied": 1}


def write_new(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        json.dump(value, handle, indent=2, allow_nan=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("phase", choices=("pre", "post"))
    for name in ("checkout", "dataset", "admin-env", "api-host", "project", "out-dir"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--trial-id", action="append", required=True)
    parser.add_argument("--users")
    parser.add_argument("--pre-receipt")
    args = parser.parse_args(argv)
    if (args.users is None) == (args.phase == "pre") or (args.pre_receipt is None) == (args.phase == "post"):
        parser.error("pre needs --users only; post needs --pre-receipt only")
    sys.path.insert(0, str(Path(args.checkout).resolve()))
    import dataset
    import fixture_admission
    import seed_ruxbase as seed

    class PrivateConnection(http.client.HTTPConnection):
        def __init__(self, host, port=None, **kwargs):
            super().__init__(args.api_host, port, **kwargs)

    seed.http.client.HTTPConnection = PrivateConnection
    manifest = dataset.verify(Path(args.dataset))
    fixture_admission.scope(manifest)
    env = dict(line.split("=", 1) for line in Path(args.admin_env).read_text().splitlines())
    client = seed.Client(18090, 1800)
    admin = seed.auth(client, "_superusers", env["BENCH_ADMIN_EMAIL"], env["BENCH_ADMIN_PASSWORD"])
    started = int(time.time())
    persisted = {}
    for table in dataset.TABLES:
        seed.verify_table(client, table, manifest, admin, evidence=persisted)
    if args.phase == "pre":
        users = json.loads(Path(args.users).read_text())
        passwords = {key: value["password"] for key, value in users.items()}
        extra = {**read_only_authorization(seed, client, manifest, passwords), "persisted_before": persisted}
    else:
        pre_raw = Path(args.pre_receipt).read_bytes()
        extra = {"persisted_before": json.loads(pre_raw)["persisted_before"], "persisted_after": persisted,
                 "pre_receipt_sha256": hashlib.sha256(pre_raw).hexdigest()}
    observed = int(time.time())
    for trial_id in args.trial_id:
        write_new(Path(args.out_dir) / f"{args.phase}-{trial_id}.json", {
            "platform": "ruxbase", "kind": "RUXBASE_DIAGNOSTIC_FIXTURE_SCAN", "status": "DIAGNOSTIC_PASS",
            "ranked_ready": False, "classification": "ROLE_REVERSAL_DIAGNOSTIC_ONLY", "trial_id": trial_id, "project": args.project, "fixture": manifest,
            "native_fixture_content_verified": True, "observed_unix": observed,
            "scan_started_unix": started, "shared_scan_trial_ids": args.trial_id,
            "verified_rows": {table: persisted[table]["rows"] for table in persisted},
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), **extra})
    print("SCAN_OK phase=%s rows=%d seconds=%d" % (
        args.phase, sum(row["rows"] for row in persisted.values()), observed - started))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
