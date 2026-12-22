"""Deterministic fixtures: manifests from dataset.py, provisioning through the public API.

Bulk PostgreSQL seeding is deliberately not implemented: password hashes, token keys, engine
defaults and hook side effects cannot be proven equivalent to API provisioning. Snapshots
(snapshot.py) make the slow API path a one-time cost instead.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import secrets
from typing import Any, Callable

from bench import ROOT
import dataset
import seed_ruxbase
from singlehost.proc import CommandError, StackError, write_private_json

FIXTURE_VERSION = "sh-fixture-v2"  # v2: snapshots hold no realtime journal rows
FIXTURE_SEED = 42
DATASETS = (10000, 25000, 50000, 100000, 1000000)
USERS_FILE = "users.json"
SUPERUSER_FILE = "superuser.json"
USERS_PATH = f"/secrets/{USERS_FILE}"
ADMIN_EMAIL = "admin@bench.invalid"
BATCH_SETTINGS = {"enabled": True, "maxRequests": 50, "timeout": 30}
MIN_SETUP_SECONDS = 900
# Same allowance per record as the research path's extended medium budget (10800 s per 100000).
SETUP_SECONDS_PER_POST = seed_ruxbase.MEDIUM_SETUP_MAX_SECONDS / 100000
PREPARE_TIMEOUT = 1800
CHECK_TIMEOUT = 300
REQUEST_TIMEOUT_MS = 10000
STATUSES = ("PASS", "FAIL", "UNSUPPORTED")


class FixtureError(StackError):
    pass


def canonical_digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def profile_name(posts: int) -> str:
    """The canonical profile of this size, or a single-host name when dataset.py has none."""
    sizes = dataset.load_profiles()["dataset_rows"]
    return next((name for name, size in sizes.items() if size == posts), f"single-host-{posts}")


def build_manifest(posts: int, seed: int = FIXTURE_SEED) -> dict[str, Any]:
    """Same content as dataset.generate() writes, computed without writing the rows to disk."""
    if posts not in DATASETS:
        raise FixtureError("unsupported dataset size")
    manifest = dataset.manifest_header(profile_name(posts), seed, posts)
    for table in dataset.TABLES:
        hasher, count = hashlib.sha256(), 0
        for row in dataset.rows(table, posts, seed):
            hasher.update(dataset.encoded(row))
            count += 1
        manifest["tables"][table] = {"rows": count, "sha256": hasher.hexdigest()}
    manifest["total_rows"] = sum(t["rows"] for t in manifest["tables"].values())
    return manifest


def seeding_contract_digest() -> str:
    """Collections, rules, indexes and settings the seeder creates."""
    ids = {table: table for table in dataset.TABLES}
    return canonical_digest({"schemas": [seed_ruxbase.schema(t, ids) for t in dataset.TABLES],
                             "batch": BATCH_SETTINGS})


def loadgen_digest(root: Path = ROOT / "loadgen") -> str:
    """Identity of the code that creates the scenario records."""
    files = sorted(p for p in root.rglob("*") if p.is_file() and not p.name.endswith("_test.go"))
    return canonical_digest([[str(p.relative_to(root)), hashlib.sha256(p.read_bytes()).hexdigest()]
                             for p in files])


def setup_seconds(posts: int) -> int:
    return max(MIN_SETUP_SECONDS, round(posts * SETUP_SECONDS_PER_POST))


def new_superuser() -> dict[str, str]:
    return {"email": ADMIN_EMAIL, "password": secrets.token_urlsafe(24)}


def replace_password(client: seed_ruxbase.Client, bootstrap: dict) -> dict[str, str]:
    """Swap the superuser password that the engine's command line exposed for one that only ever
    travels in request bodies. The exposed one stops working here."""
    superuser = new_superuser()
    records = "/api/collections/_superusers/records"
    token = seed_ruxbase.auth(client, "_superusers", bootstrap["email"], bootstrap["password"])
    found = [r for r in seed_ruxbase.ok(client, "GET", f"{records}?perPage=30", token)["items"]
             if r.get("email") == bootstrap["email"]]
    if len(found) != 1:
        raise FixtureError("the disposable superuser was not found")
    seed_ruxbase.ok(client, "PATCH", f"{records}/{found[0]['id']}", token,
                    {"password": superuser["password"], "passwordConfirm": superuser["password"]})
    status, _ = client.request("POST", "/api/collections/_superusers/auth-with-password", None,
                               {"identity": bootstrap["email"], "password": bootstrap["password"]})
    if status == 200:
        raise FixtureError("the first superuser password still works")
    return superuser


def enable_batch(client: seed_ruxbase.Client, superuser: dict) -> None:
    token = seed_ruxbase.auth(client, "_superusers", superuser["email"], superuser["password"])
    settings = seed_ruxbase.ok(client, "PATCH", "/api/settings", token, {"batch": BATCH_SETTINGS})
    if any(settings.get("batch", {}).get(k) != v for k, v in BATCH_SETTINGS.items()):
        raise FixtureError("the batch settings were not applied")


def provision(stack: Any, manifest: dict, work: Path,
              client_factory: Callable[..., Any] = seed_ruxbase.Client) -> dict[str, Any]:
    """Seed a fresh running application; returns the credentials to keep in the private cache."""
    bootstrap = new_superuser()
    stack.upsert_superuser(bootstrap["email"], bootstrap["password"])
    client = client_factory(stack.app_port(), setup_seconds(manifest["post_count"]))
    try:
        superuser = replace_password(client, bootstrap)
        enable_batch(client, superuser)
        receipt = seed_ruxbase.seed(client, manifest, superuser["email"], superuser["password"],
                                    work / "seed")
    except seed_ruxbase.SeedError as exc:
        raise FixtureError(f"seeding failed: {exc}") from exc
    except (OSError, ValueError) as exc:
        raise FixtureError(f"seeding failed: {type(exc).__name__}") from exc
    if receipt["status"] != "DIAGNOSTIC_PASS":
        raise FixtureError("the seeded fixture was not verified")
    users = json.loads((work / "seed" / "users.local.json").read_text())
    return {"users": users, "superuser": superuser}


def install_users(stack: Any, users: dict) -> None:
    """Expose ordinary-user credentials to the load generator only, through a private mount."""
    write_private_json(stack.secrets_dir / USERS_FILE, users)


def admin_spec(scenarios: list[str], posts: int, superuser: dict, base_url: str,
               fixture_seed: int = FIXTURE_SEED) -> dict[str, Any]:
    """Specification for the untimed `prepare` and `check` commands; never used for `run`."""
    return {"schema": 1, "trial_id": "setup", "scenario": "", "model": "duration",
            "concurrency": 1, "duration_ms": 0, "requests": 0, "warmup_ms": 0,
            "seed": fixture_seed, "timeout_ms": REQUEST_TIMEOUT_MS, "base_url": base_url,
            "post_count": posts, "fixture_seed": fixture_seed, "users_file": USERS_PATH,
            "options": {"scenarios": list(scenarios), "admin_email": superuser["email"],
                        "admin_password": superuser["password"]}}


def prepare(stack: Any, spec: dict) -> None:
    stack.exec("loadgen", "/loadgen", "prepare", label="preparing scenarios",
               stdin=json.dumps(spec), timeout=PREPARE_TIMEOUT)


def check(stack: Any, spec: dict) -> dict[str, Any]:
    """Run authorization and semantic probes; a crash or unreadable answer is a FAIL."""
    try:
        output = stack.exec("loadgen", "/loadgen", "check", label="checking scenarios",
                            stdin=json.dumps(spec), timeout=CHECK_TIMEOUT)
    except CommandError as exc:
        output = exc.stdout
    except StackError as exc:
        return {"status": "FAIL", "detail": str(exc), "checks": {}}
    try:
        result = json.loads(output)
        checks = {re.sub(r"[^\w.:-]", "_", name): {"status": c["status"],
                                                 "detail": str(c.get("detail", ""))[:300]}
                  for name, c in result["checks"].items()}
        statuses = {c["status"] for c in checks.values()} | {result["status"]}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"status": "FAIL", "detail": "unreadable check result", "checks": {}}
    if not checks or not statuses <= set(STATUSES):
        return {"status": "FAIL", "detail": "incomplete check result", "checks": checks}
    status = next((s for s in ("FAIL", "UNSUPPORTED") if s in statuses), "PASS")
    return {"status": status, "detail": "", "checks": checks}
