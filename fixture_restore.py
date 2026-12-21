"""Reproducible fixture snapshot and restore between trials (disposable deployments only).

snapshot: pg_dump -Fc of the deployment database, recorded with a SHA-256.
restore:  refuses unless the dump still matches its recorded SHA-256; stops the
          app (quiesce), runs pg_restore --clean, starts the app, waits for
          health, then verifies the restored tables with the native scan.
Every step runs with argument lists, never through an interpolated shell.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import dataset
import fixture_scan_driver as scan_driver

HEALTH_TIMEOUT_SECONDS = 120
HEALTH_POLL_SECONDS = 2
DUMP_NAME = "fixture.dump"
CONTAINER_DUMP = "/tmp/" + DUMP_NAME


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(args, cwd=None, timeout=600, stdin=None):
    return subprocess.run(args, cwd=cwd, input=stdin, capture_output=True, text=True,
                          check=True, timeout=timeout).stdout


def snapshot(container, out_dir):
    """Dump the database into a new directory and record its digest. Refuses overwrite."""
    out_dir = Path(out_dir)
    out_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    run(["docker", "exec", container, "sh", "-c",
         'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f ' + CONTAINER_DUMP])
    dump = out_dir / DUMP_NAME
    run(["docker", "cp", container + ":" + CONTAINER_DUMP, str(dump)])
    run(["docker", "exec", container, "rm", "-f", CONTAINER_DUMP])
    dump.chmod(0o600)
    record = {"dump": DUMP_NAME, "sha256": sha256_file(dump), "bytes": dump.stat().st_size}
    (out_dir / "snapshot.json").write_text(json.dumps(record, indent=2) + "\n")
    return record


def verify_snapshot(directory):
    record = json.loads((Path(directory) / "snapshot.json").read_text())
    dump = Path(directory) / record["dump"]
    need(sha256_file(dump) == record["sha256"], "snapshot digest mismatch; refusing restore")
    return dump, record


def wait_healthy(deployment, service, runner=run, clock=time, sleep_seconds=HEALTH_POLL_SECONDS):
    deadline = clock.monotonic() + HEALTH_TIMEOUT_SECONDS
    while clock.monotonic() < deadline:
        state = runner(["docker", "compose", "-f", "compose.json", "ps", "--format", "{{.Service}} {{.State}} {{.Health}}"],
                       cwd=deployment).splitlines()
        for line in state:
            parts = line.split()
            if parts and parts[0] == service and "running" in parts[1:2] and (len(parts) < 3 or parts[2] in ("", "healthy")):
                return True
        clock.sleep(sleep_seconds)
    raise ValueError(service + " did not become healthy in time")


def restore(deployment, snapshot_dir, manifest, runner=run):
    """Restore the snapshot, then verify the restored tables against the manifest."""
    deployment = Path(deployment)
    dump, record = verify_snapshot(snapshot_dir)
    container = scan_driver.compose_container(deployment, "postgres")
    runner(["docker", "compose", "-f", "compose.json", "stop", "app"], cwd=deployment)
    runner(["docker", "cp", str(dump), container + ":" + CONTAINER_DUMP])
    runner(["docker", "exec", container, "sh", "-c",
            'pg_restore --clean --if-exists --no-owner --no-privileges -U "$POSTGRES_USER" -d "$POSTGRES_DB" '
            + CONTAINER_DUMP])
    runner(["docker", "exec", container, "rm", "-f", CONTAINER_DUMP])
    runner(["docker", "compose", "-f", "compose.json", "start", "app"], cwd=deployment)
    wait_healthy(deployment, "app", runner)
    tables = scan_driver.scan_tables(scan_driver.psql_stdin(container), manifest)
    return {"status": "RESTORED_AND_SCAN_MATCHED", "dump_sha256": record["sha256"],
            "rows": {t: v["rows"] for t, v in tables.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("--deployment", required=True)
    snap.add_argument("--out", required=True)
    rest = sub.add_parser("restore")
    rest.add_argument("--deployment", required=True)
    rest.add_argument("--snapshot", required=True)
    rest.add_argument("--dataset", required=True, help="verified fixture directory for the snapshot")
    args = parser.parse_args()
    try:
        if args.cmd == "snapshot":
            container = scan_driver.compose_container(Path(args.deployment), "postgres")
            result = snapshot(container, args.out)
        else:
            result = restore(args.deployment, args.snapshot, dataset.verify(args.dataset))
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        print(f"Fixture {args.cmd} failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
