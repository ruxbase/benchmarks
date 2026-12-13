#!/usr/bin/env python3
"""Bounded benchmark foundation. Plan only, plus a read-only k6 diagnostic."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
RANKED = ("ruxbase", "supabase", "appwrite", "trailbase")
ALLOWED_HEADERS = {"authorization", "apikey", "x-appwrite-project", "x-appwrite-jwt"}


def load_profiles():
    return json.loads((ROOT / "configs/profiles.json").read_text())


def plan(mode, platforms=None):
    cfg = load_profiles()
    if tuple(cfg["ranked_platforms"]) != RANKED:
        raise ValueError("unexpected ranked platform list")
    if platforms is None:
        platforms = list(RANKED) if mode == "competitive" else ["ruxbase"]
    if not platforms or len(set(platforms)) != len(platforms) or any(p not in RANKED for p in platforms):
        raise ValueError("select unique supported ranked platforms")
    if mode != "competitive" and len(platforms) != 1:
        raise ValueError("quick and standard are single-platform modes")
    profile = cfg["modes"][mode]
    budgets = profile["budgets"]
    if any(type(v) is not int or v <= 0 for v in budgets.values()):
        raise ValueError("invalid budget")
    total = sum(budgets.values()) * len(platforms)
    if total > profile["cap_seconds"]:
        raise ValueError("campaign exceeds measurement cap")
    return {"status": "PLAN_ONLY", "mode": mode, "platforms": platforms,
            "dataset_rows": cfg["dataset_rows"][profile["dataset"]],
            "per_platform_seconds": sum(budgets.values()), "total_seconds": total,
            "cap_seconds": profile["cap_seconds"], "budgets": budgets,
            "resource_capture": "planned concurrently", "setup_included": False}


def validate_fixture(fixture, allow_remote=False):
    if not isinstance(fixture, dict) or set(fixture) != {"platform", "origin", "path", "expected_path", "expected_id", "headers"}:
        raise ValueError("fixture must contain only documented fields")
    if fixture["platform"] not in RANKED:
        raise ValueError("unsupported platform")
    origin = fixture["origin"]
    if not isinstance(origin, str) or re.search(r"[\s\\\x00-\x1f]", origin):
        raise ValueError("invalid origin")
    url = urlsplit(origin)
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.password is not None or url.path not in ("", "/") or url.query or url.fragment or url.port == 0:
        raise ValueError("origin must be HTTP(S) without credentials or path")
    try:
        local = ipaddress.ip_address(url.hostname).is_loopback
    except ValueError:
        local = url.hostname == "localhost"
    if not local and not allow_remote:
        raise ValueError("remote origin requires --allow-remote-disposable")
    if not local and url.scheme != "https":
        raise ValueError("remote smoke requires HTTPS to protect user credentials")
    path = fixture["path"]
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") or re.search(r"[\s\\#\x00-\x1f]", path) or "?" in path or "%" in path:
        raise ValueError("path must be a same-origin literal record path without query or percent encoding")
    parts = fixture["expected_path"]
    if not isinstance(parts, list) or not parts or any(not ((isinstance(p, str) and p and p not in ("__proto__", "constructor", "prototype")) or (type(p) is int and p >= 0)) for p in parts):
        raise ValueError("expected_path must contain JSON keys or array indices")
    if not isinstance(fixture["expected_id"], str) or not fixture["expected_id"] or fixture["expected_id"] == "replace_with_seeded_id":
        raise ValueError("provide a seeded record ID")
    headers = fixture["headers"]
    if not isinstance(headers, dict) or not headers:
        raise ValueError("ordinary-user authentication headers required")
    names = set()
    for key, spec in headers.items():
        if key.lower() not in ALLOWED_HEADERS or key.lower() in names or not isinstance(spec, dict) or set(spec) != {"env", "prefix"}:
            raise ValueError("invalid header specification")
        names.add(key.lower())
        if not isinstance(spec["env"], str) or not re.fullmatch(r"BENCH_[A-Z0-9_]+", spec["env"]) or spec["prefix"] not in ("", "Bearer "):
            raise ValueError("use BENCH_* environment names and a permitted prefix")
        value = os.environ.get(spec["env"], "")
        if not value or "\r" in value or "\n" in value:
            raise ValueError("required credential environment variable missing or invalid")
    if not names.intersection({"authorization", "x-appwrite-jwt"}):
        raise ValueError("ordinary-user token required; API key alone is insufficient")
    return fixture


def smoke(fixture_path, confirmed, allow_remote=False):
    if not confirmed:
        raise ValueError("--confirm-disposable is required; never use production")
    fixture = validate_fixture(json.loads(Path(fixture_path).read_text()), allow_remote)
    executable = shutil.which("k6")
    if not executable:
        raise ValueError("k6 is not installed")
    results = ROOT / "results"
    results.mkdir(mode=0o700, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="smoke-", dir=results))
    summary = run_dir / "summary.json"
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "SYSTEMROOT", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR")}
    for spec in fixture["headers"].values():
        env[spec["env"]] = os.environ[spec["env"]]
    env["BENCH_FIXTURE_JSON"] = json.dumps(fixture)
    env["BENCH_SUMMARY_PATH"] = str(summary)
    status = "FAIL"
    try:
        proc = subprocess.run([executable, "run", "--quiet", str(ROOT / "workloads/read-smoke.js")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, check=False)
        if proc.returncode == 0 and summary.is_file():
            data = json.loads(summary.read_text())
            if (data.get("valid_reads", 0) == 150 and data.get("invalid_reads") == 0 and data.get("dropped_iterations") == 0):
                status = "PASS"
    except subprocess.TimeoutExpired:
        status = "TIMEOUT"
    finally:
        (run_dir / "status.json").write_text(json.dumps({"status": status, "kind": "READ_SMOKE_ONLY", "platform": fixture["platform"]}, indent=2) + "\n")
        print(f"{status}: diagnostic evidence in {run_dir}")
    return 0 if status == "PASS" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor")
    p = sub.add_parser("plan")
    p.add_argument("--mode", choices=("quick", "standard", "competitive"), default="standard")
    p.add_argument("--platforms", type=lambda s: s.split(","))
    s = sub.add_parser("smoke")
    s.add_argument("--fixture", required=True)
    s.add_argument("--confirm-disposable", action="store_true")
    s.add_argument("--allow-remote-disposable", action="store_true")
    args = parser.parse_args()
    try:
        if args.cmd == "doctor":
            print(json.dumps({"python": sys.version.split()[0], "k6": bool(shutil.which("k6")), "docker": bool(shutil.which("docker")), "competitive_ready": False}, indent=2))
            return 0
        if args.cmd == "plan":
            print(json.dumps(plan(args.mode, args.platforms), indent=2))
            return 0
        return smoke(args.fixture, args.confirm_disposable, args.allow_remote_disposable)
    except (ValueError, OSError, KeyError, TypeError):
        print("Input/environment validation failed; verify fixture, credentials and required tools. No credentials printed.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
