#!/usr/bin/env python3
"""Prepare an isolated Ruxbase diagnostic deployment and inspect rendered Compose inventories."""
import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
import subprocess
from pathlib import Path
import re
import secrets
import sys

from sources import verify_source, git

PG_IMAGE = "pgvector/pgvector:0.8.7-pg18-trixie@sha256:ab49524d18df7200b74ac9a475e1db6297fc1eb57da4c214c63d10ecc4b754fa"
GIB = 1024 ** 3


def compose_model(checkout, revision, project, port):
    if not re.fullmatch(r"rbbench-[a-f0-9]{12}", project):
        raise ValueError("invalid project name")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("invalid local API port")
    return {
        "name": project,
        "services": {
            "postgres": {
                "image": PG_IMAGE,
                "environment": {"POSTGRES_USER": "bench_owner", "POSTGRES_PASSWORD": "${BENCH_DB_PASSWORD:?required}", "POSTGRES_DB": "ruxbase"},
                "command": ["postgres", "-c", "wal_level=logical", "-c", "max_replication_slots=10", "-c", "max_wal_senders=10", "-c", "max_slot_wal_keep_size=1GB"],
                "healthcheck": {"test": ["CMD", "pg_isready", "-h", "127.0.0.1", "-U", "bench_owner", "-d", "ruxbase"], "interval": "3s", "timeout": "3s", "retries": 20},
                "cpus": 3, "mem_limit": 4 * GIB,
                "volumes": ["pgdata:/var/lib/postgresql"]
            },
            "app": {
                "build": {"context": str(checkout), "dockerfile": "Dockerfile", "args": {"RUXBASE_SOURCE_REVISION": revision}},
                "image": f"{project}-app:{revision[:12]}",
                "depends_on": {"postgres": {"condition": "service_healthy"}},
                "environment": {"DATABASE_URL": "postgres://bench_owner:${BENCH_DB_PASSWORD:?required}@postgres:5432/ruxbase?sslmode=disable"},
                "ports": [{"target": 8090, "published": str(port), "host_ip": "127.0.0.1", "protocol": "tcp"}],
                "cpus": 2, "mem_limit": 2 * GIB,
                "volumes": ["appdata:/app/ruxbase_data"]
            }
        },
        "volumes": {"pgdata": {}, "appdata": {}}
    }


def prepare_ruxbase(checkout, out, port=18090, lock_path=None):
    checkout = Path(checkout).resolve(strict=True)
    out = Path(out).resolve()
    if out == checkout or checkout in out.parents:
        raise ValueError("deployment output must be outside source checkout")
    verified = verify_source("ruxbase", checkout, lock_path)
    # A fresh source tree is required: ignored files can affect the Docker build.
    if git(checkout, "ls-files", "--others", "--ignored", "--exclude-standard"):
        raise ValueError("use a fresh checkout without ignored build-context files")
    project = "rbbench-" + secrets.token_hex(6)
    model = compose_model(checkout, verified["commit"], project, port)
    import platform_envelope
    shared=platform_envelope.enabled()
    if shared:
        model=platform_envelope.transform(model,"ruxbase")
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    compose = out / "compose.json"
    compose.write_text(json.dumps(model, indent=2) + "\n")
    env = out / ".env"
    with os.fdopen(os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fp:
        fp.write("BENCH_DB_PASSWORD=" + secrets.token_hex(32) + "\n")
    receipt = {
        "status": "PREPARED_NOT_STARTED", "platform": "ruxbase",
        "purpose": "LOCAL_DIAGNOSTIC_ONLY", "ranked_ready": False,
        "source_commit": verified["commit"], "source_tree": verified["tree"],
        "project": project, "origin": f"http://127.0.0.1:{port}",
        "compose_sha256": hashlib.sha256(compose.read_bytes()).hexdigest(),
        "cpu_budget": 3 if shared else 5, "memory_bytes": 6 * GIB,
        "shared_envelope_diagnostic": shared,
        "database_image_requested": PG_IMAGE, "app_image_verified": False,
        "database_role_profile": "legacy owner-capable bootstrap; not strict RLS qualification",
    }
    (out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def memory_bytes(value):
    # Compose config JSON may emit integer bytes or binary-unit strings.
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str):
        m = re.fullmatch(r"([0-9]+)(b|k|kb|m|mb|g|gb)?", value.lower())
        if m and int(m[1]) > 0:
            unit = m[2] or "b"
            return int(m[1]) * {"b": 1, "k": 1024, "kb": 1024, "m": 1024**2, "mb": 1024**2, "g": GIB, "gb": GIB}[unit]
    raise ValueError("invalid or absent memory limit")


def cpu_count(value):
    if isinstance(value, bool):
        raise ValueError("invalid CPU limit")
    try:
        v = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid CPU limit") from exc
    if not v.is_finite() or v <= 0:
        raise ValueError("invalid CPU limit")
    return v


def inventory(model, cpu_budget=5, memory_budget=6 * GIB):
    """Read-only static inventory, not evidence of running cgroups or isolation."""
    services = model.get("services")
    if not isinstance(services, dict) or not services:
        raise ValueError("missing services")
    total_cpu, total_mem = Decimal(0), 0
    issues, output = [], {}
    cpu_budget = cpu_count(cpu_budget)
    memory_budget = memory_bytes(memory_budget)
    for name, svc in sorted(services.items()):
        if not isinstance(svc, dict) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            raise ValueError("invalid service definition")
        deploy = svc.get("deploy") or {}
        limits = ((deploy.get("resources") or {}).get("limits") or {})
        # Reject ambiguous or scaled topologies rather than undercounting.
        if svc.get("profiles") or svc.get("scale", 1) != 1 or deploy.get("replicas", 1) != 1:
            issues.append(f"{name}: profile/replica topology requires explicit resolution")
        try:
            cpu = cpu_count(svc.get("cpus", limits.get("cpus")))
            mem = memory_bytes(svc.get("mem_limit", limits.get("memory")))
            if ("cpus" in svc and "cpus" in limits and cpu != cpu_count(limits["cpus"])) or ("mem_limit" in svc and "memory" in limits and mem != memory_bytes(limits["memory"])):
                raise ValueError("conflicting resource limits")
            total_cpu += cpu
            total_mem += mem
        except ValueError:
            cpu, mem = None, None
            issues.append(f"{name}: missing, invalid or conflicting CPU/RAM limits")
        image = svc.get("image", "")
        pinned = isinstance(image, str) and bool(re.fullmatch(r"[a-zA-Z0-9._:/-]+@sha256:[a-f0-9]{64}", image))
        if not pinned:
            issues.append(f"{name}: image digest unresolved")
        if svc.get("build"):
            issues.append(f"{name}: local build identity requires runtime evidence")
        if svc.get("network_mode") or svc.get("pid") == "host" or svc.get("ipc") == "host" or svc.get("privileged") or svc.get("devices") or svc.get("container_name"):
            issues.append(f"{name}: isolation-sensitive configuration requires review")
        for port in svc.get("ports", []):
            if not isinstance(port, dict) or port.get("host_ip") not in ("127.0.0.1", "::1"):
                issues.append(f"{name}: non-loopback or unresolved published port")
        for vol in svc.get("volumes", []):
            if not isinstance(vol, dict) or vol.get("type") != "volume":
                issues.append(f"{name}: bind/unknown mount requires isolation review")
        # Do not output raw image strings, environment, commands, or bind paths.
        output[name] = {"cpu_limit": str(cpu) if cpu is not None else None,
                        "memory_bytes": mem, "digest_pinned": pinned,
                        "local_build": bool(svc.get("build"))}
    for kind in ("volumes", "networks"):
        for definition in (model.get(kind) or {}).values():
            if isinstance(definition, dict) and definition.get("external"):
                issues.append(f"external {kind}: isolation requires review")
    if total_cpu > cpu_budget or total_mem > memory_budget:
        issues.append("aggregate limits exceed selected stack budget")
    return {"status": "REVIEW_REQUIRED" if issues else "STATIC_CHECK_PASS",
            "services": output, "cpu_limits_sum": str(total_cpu),
            "memory_limits_sum_bytes": total_mem, "issues": issues,
            "runtime_verified": False, "ranked_ready": False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    prep = sub.add_parser("prepare-ruxbase")
    prep.add_argument("--checkout", required=True)
    prep.add_argument("--out", required=True)
    prep.add_argument("--port", type=int, default=18090)
    prep.add_argument("--confirm-disposable", action="store_true")
    prep.add_argument("--source-lock", help="selected source lock; default is the canonical lock")
    audit = sub.add_parser("inventory")
    audit.add_argument("--compose-json", required=True)
    audit.add_argument("--cpu-budget", default="5")
    audit.add_argument("--memory-budget", default="6g")
    args = p.parse_args()
    try:
        if args.cmd == "prepare-ruxbase":
            if not args.confirm_disposable:
                raise ValueError("disposable confirmation required")
            result = prepare_ruxbase(args.checkout, args.out, args.port, args.source_lock)
        else:
            model = json.loads(Path(args.compose_json).read_text())
            result = inventory(model, args.cpu_budget, args.memory_budget)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 1 if result["status"] == "REVIEW_REQUIRED" else 0
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError, subprocess.SubprocessError) as exc:
        print(f"Deployment validation failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
