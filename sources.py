#!/usr/bin/env python3
"""Inspect proposed source pins and verify an existing clean local checkout."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

from bench import RANKED, ROOT


CANONICAL_LOCK = ROOT / "configs/sources.lock.json"


def load_lock(path=None):
    """Load a source lock; the canonical lock unless an explicit selected lock is given."""
    lock = json.loads(Path(path or CANONICAL_LOCK).read_text())
    if lock["schema"] != 1 or set(lock["platforms"]) != set(RANKED):
        raise ValueError("unexpected source lock")
    for entry in lock["platforms"].values():
        for key in ("commit", "tree"):
            if not re.fullmatch(r"[0-9a-f]{40}", entry[key]):
                raise ValueError("invalid source revision")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", entry["repository"], flags=re.ASCII):
            raise ValueError("invalid repository")
    return lock


def git(checkout, *args):
    return subprocess.run(["git", "-C", str(checkout), *args], capture_output=True,
                          text=True, check=True, timeout=15).stdout.strip()


def verify_source(platform, checkout, lock_path=None):
    entry = load_lock(lock_path)["platforms"][platform]
    checkout = Path(checkout).resolve(strict=True)
    if Path(git(checkout, "rev-parse", "--show-toplevel")).resolve() != checkout:
        raise ValueError("checkout must be repository root")
    commit = git(checkout, "rev-parse", "HEAD")
    tree = git(checkout, "rev-parse", "HEAD^{tree}")
    dirty = bool(git(checkout, "status", "--porcelain", "--untracked-files=all"))
    if (commit, tree) != (entry["commit"], entry["tree"]) or dirty:
        raise ValueError("checkout revision mismatch or dirty working tree")
    return {"platform": platform, "commit": commit, "tree": tree,
            "source_verified": True, "runtime_verified": False,
            "image_digests": entry["image_digests"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    check = commands.add_parser("verify")
    check.add_argument("--platform", choices=RANKED, required=True)
    check.add_argument("--checkout", required=True)
    check.add_argument("--lock", help="selected source lock; default is the canonical lock")
    args = parser.parse_args()
    try:
        result = load_lock() if args.command == "list" else verify_source(args.platform, args.checkout, args.lock)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"Source verification failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
