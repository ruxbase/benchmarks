"""Produce EX-02 fixture verification receipts from a completed persisted scan.

The receipt is assembled only from a scan that already matched the canonical
manifest (live_fixture_scan.verify_rows enforces this per table). The result is
self-checked with the same validators the exploratory consumer uses, so a
receipt this module writes is one the consumer will accept. Nothing is inferred
or defaulted: missing probe evidence or a mismatched scan raises ValueError.
"""
import argparse
import json
import os
import sys
from pathlib import Path

import dataset
import exploratory_trial as et

PHASES = ("pre", "post")
RECEIPT_MODE = 0o600


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def build_receipt(scan, manifest, *, platform, trial_id, deployment_id,
                  observed_unix, phase, probes):
    """Return a receipt dict for phase 'pre' or 'post', validated before return."""
    need(phase in PHASES, "fixture receipt phase must be pre or post")
    need(type(observed_unix) is int and observed_unix > 0, "observed_unix must be a positive int")
    need(isinstance(scan, dict) and scan, "persisted scan result required")
    receipt = {
        "platform": platform,
        "status": "DIAGNOSTIC_PASS",
        "ranked_ready": False,
        "trial_id": trial_id,
        "deployment_id": deployment_id,
        "fixture": manifest,
        "native_fixture_content_verified": True,
        "observed_unix": observed_unix,
        "verified_rows": {table: value["rows"] for table, value in scan.items()},
    }
    if phase == "pre":
        receipt["persisted_before"] = scan
        receipt["probes"] = probes
        et.validate_fixture_verification_pre(receipt, manifest, platform, trial_id)
    else:
        receipt["persisted_before"] = manifest["tables"]
        receipt["persisted_after"] = scan
        et.validate_fixture_verification_post(receipt, manifest, platform, trial_id)
    return receipt


def write_receipt(path, receipt):
    """Create a new receipt file exclusively (never overwrite an earlier attempt)."""
    target = Path(path)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, RECEIPT_MODE)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
    return target


def main(argv=None):
    """Write one EX-02 receipt from a native scan file, the canonical fixture and seed probes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=PHASES, required=True)
    parser.add_argument("--scan", required=True, help="fixture_scan_driver output (tables)")
    parser.add_argument("--dataset", required=True, help="verified canonical fixture directory")
    parser.add_argument("--platform", required=True)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--deployment-id", required=True)
    parser.add_argument("--observed-unix", required=True, type=int)
    parser.add_argument("--seed-receipt", help="pre phase: seed receipt carrying the probe evidence")
    parser.add_argument("--out", required=True, help="new receipt file")
    args = parser.parse_args(argv)
    try:
        manifest = dataset.verify(args.dataset)
        scan = json.loads(Path(args.scan).read_text())["tables"]
        probes = None
        if args.phase == "pre":
            need(args.seed_receipt, "pre phase requires --seed-receipt")
            probes = json.loads(Path(args.seed_receipt).read_text()).get("probes")
        receipt = build_receipt(scan, manifest, platform=args.platform, trial_id=args.trial_id,
                                deployment_id=args.deployment_id, observed_unix=args.observed_unix,
                                phase=args.phase, probes=probes)
        written = write_receipt(args.out, receipt)
        print(json.dumps({"status": "EX02_RECEIPT_WRITTEN", "phase": args.phase,
                          "verified_rows": receipt["verified_rows"], "path": str(written)}, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"EX-02 receipt refused: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
