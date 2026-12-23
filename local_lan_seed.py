#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN seeding wrapper: the official seed_ruxbase with a longer setup window.

Setup is not measured. The official CLI caps setup at 600 seconds, which the
medium fixture (200,700 rows) exceeds at the observed insertion rate. This wrapper
imports the official module and calls its functions unchanged, changing only the
setup window range for the local profile.
"""

import argparse
import http.client
import json
import os
import subprocess
import sys

import dataset
import seed_ruxbase

MIN_SETUP_SECONDS = 30
MAX_SETUP_SECONDS = 3600


def parse_setup_seconds(value):
    """Accept an integer setup window within the local bounds; refuse everything else."""
    if not value.isdigit():
        raise argparse.ArgumentTypeError("setup seconds must be an integer")
    seconds = int(value)
    if not MIN_SETUP_SECONDS <= seconds <= MAX_SETUP_SECONDS:
        raise argparse.ArgumentTypeError("setup seconds outside the local window 30..3600")
    return seconds


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployment", required=True)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--out", required=True, help="new private directory outside source and benchmark checkouts")
    parser.add_argument("--setup-seconds", type=parse_setup_seconds, default=MAX_SETUP_SECONDS)
    parser.add_argument("--confirm-disposable", action="store_true")
    args = parser.parse_args(argv)
    try:
        seed_ruxbase.require(args.confirm_disposable, "disposable confirmation required")
        port = seed_ruxbase.deployment_origin(args.deployment)
        manifest = dataset.verify(args.dataset)
        seed_ruxbase.require(manifest["profile"] in ("small", "medium"), "only small/medium diagnostic seeding supported")
        email, password = os.environ.get("BENCH_ADMIN_EMAIL"), os.environ.get("BENCH_ADMIN_PASSWORD")
        seed_ruxbase.require(email and password, "set admin credentials in environment")
        result = seed_ruxbase.seed(seed_ruxbase.Client(port, args.setup_seconds), manifest, email, password, args.out)
        print(json.dumps({k: v for k, v in result.items() if k != "fixture"}, indent=2))
        return 0
    except seed_ruxbase.SeedError as exc:
        print(f"Diagnostic seeding failed: {exc}", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException,
            subprocess.SubprocessError) as exc:
        print(f"Diagnostic seeding failed: {type(exc).__name__}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
