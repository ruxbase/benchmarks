#!/usr/bin/env python3
"""Live fixture and integrity verification for one LAN platform. Read-only, through the LAN endpoint.

Every call re-reads the platform as it stands, and a stored receipt never satisfies a check. Two proofs:
  1. persisted content: every table's canonical row count and SHA-256 digest against the dataset manifest,
     read where the data lives (ruxbase and appwrite through their API from inside the SUT, so superuser and setup
     credentials never leave it; trailbase from the SUT SQLite depot; supabase from its Postgres container),
     including the native auth association;
  2. ordinary-user authorization: the seeded user's own record reads back exactly, another tenant's record
     is denied, and an anonymous request is denied. Only GET requests are sent.
The lifecycle runs the same proof before each workload (fixture) and after it (integrity).
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import auth_probe as ap
import competitor_fixtures as cf
import dataset
import local_lan_profile as lp
import local_lan_rehearsal as lr
import read_bench as rb
import seed_appwrite as sa
import seed_ruxbase as sr
from local_lan_runner import LOOPBACK_PLACEHOLDER

REPO = Path(__file__).resolve().parent
VERIFY_TENANT = 0
VERIFY_OWNER = 0
PLAN_RATE = 10
PLAN_SECONDS = 10
SCAN_DEADLINE_SECONDS = 900
SCAN_TIMEOUT_SECONDS = 600
# Total rows of the medium fixture (seed 42): 100 tenants, 200 users, 400 categories, 100,000 posts, 100,000 comments.
# This count is only a size guard; the per-table digests against the manifest bind the content.
CANONICAL_RECORD_COUNT = 200_700
DENIED_STATUSES = (401, 403, 404)
SUPABASE_DB_CONTAINER = "supabase-db"
SQL_SCAN_MODULES = ("dataset", "live_fixture_scan", "seed_supabase")
SQLITE_SCAN_MODULES = ("dataset", "live_fixture_scan")

# SUT-side scripts run as `python3 -c SCRIPT ...`, so stdin carries the manifest. Each prints one JSON
# object (or a fixed failure message) and never prints a credential.
# Privileged persisted scans run inside the SUT, so superuser and setup credentials never leave it. Each
# script takes its settings as argv, reads the manifest on stdin, prints one JSON object with module hashes and
# canonical per-table counts and digests, or prints a fixed failure class and exits non-zero.
RUXBASE_SCAN_SCRIPT = """\
import hashlib, json, sys, urllib.request
bench, env_path, port, host, deadline = sys.argv[1:6]
sys.path.insert(0, bench)
import dataset, seed_ruxbase as sr
manifest = json.load(sys.stdin)
def admin_token():
    values = {}
    for line in open(env_path, encoding="utf-8"):
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.strip().partition("=")
            values[key] = value.strip().strip('"').strip("'")
    email, password = values.get("BENCH_ADMIN_EMAIL"), values.get("BENCH_ADMIN_PASSWORD")
    if not email or not password:
        raise ValueError("admin credentials missing")
    body = json.dumps({"identity": email, "password": password}).encode()
    request = urllib.request.Request(
        f"http://{host}:{port}/api/collections/_superusers/auth-with-password",
        data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())["token"]
try:
    token = admin_token()
    client = sr.Client(int(port), int(deadline), host=host)
    digests = {}
    for table in dataset.TABLES:
        sr.verify_table(client, table, manifest, token, evidence=digests)
except Exception as exc:
    sys.exit("persisted scan failed: " + type(exc).__name__ + ": " + str(exc)[:200])
modules = {m.__name__: hashlib.sha256(open(m.__file__, "rb").read()).hexdigest() for m in (dataset, sr)}
sys.stdout.write(json.dumps({"modules": modules, "tables": digests}, sort_keys=True))
"""

APPWRITE_SCAN_SCRIPT = """\
import hashlib, json, sys
bench, key_path, port, host, project, deadline = sys.argv[1:7]
sys.path.insert(0, bench)
import competitor_fixtures as cf, dataset, seed_appwrite as sa
manifest = json.load(sys.stdin)
try:
    key = json.load(open(key_path, encoding="utf-8")).get("key")
    if not isinstance(key, str) or not key:
        raise ValueError("appwrite setup key missing")
    client = sa.Client(int(port), project, int(deadline), host=host)
    mapping = {user["id"]: user["id"] for user in cf.canonical_users(manifest)}
    digests = {table: sa.scan_table(client, table, manifest, mapping, key) for table in dataset.TABLES}
except Exception as exc:
    sys.exit("persisted scan failed: " + type(exc).__name__ + ": " + str(exc)[:200])
modules = {m.__name__: hashlib.sha256(open(m.__file__, "rb").read()).hexdigest() for m in (cf, dataset, sa)}
sys.stdout.write(json.dumps({"modules": modules, "tables": digests}, sort_keys=True))
"""

TRAILBASE_SCAN_SCRIPT = """\
import hashlib, json, sys
bench, db_path, map_path = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, bench)
import dataset, live_fixture_scan
manifest = json.load(sys.stdin)
with open(map_path, encoding="utf-8") as fp:
    mapping = json.load(fp)
try:
    tables = live_fixture_scan.sqlite_scan(db_path, manifest, mapping)
except Exception as exc:
    sys.exit("persisted scan failed: " + type(exc).__name__ + ": " + str(exc)[:200])
modules = {m.__name__: hashlib.sha256(open(m.__file__, "rb").read()).hexdigest() for m in (dataset, live_fixture_scan)}
sys.stdout.write(json.dumps({"modules": modules, "tables": tables}, sort_keys=True))
"""

SUPABASE_SCAN_SCRIPT = """\
import hashlib, json, subprocess, sys
bench, map_path, container = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, bench)
import dataset, live_fixture_scan, seed_supabase
manifest = json.load(sys.stdin)
with open(map_path, encoding="utf-8") as fp:
    mapping = seed_supabase.auth_mapping(manifest, json.load(fp))
def sql(query):
    done = subprocess.run(["docker", "exec", "-i", container, "psql", "-U", "postgres", "-d", "postgres",
                           "-At", "-c", query], capture_output=True, text=True, timeout=600, check=True)
    return done.stdout
try:
    tables = live_fixture_scan.postgres_scan(sql, manifest, mapping)
except Exception as exc:
    sys.exit("persisted scan failed: " + type(exc).__name__ + ": " + str(exc)[:200])
modules = {m.__name__: hashlib.sha256(open(m.__file__, "rb").read()).hexdigest()
           for m in (dataset, live_fixture_scan, seed_supabase)}
sys.stdout.write(json.dumps({"modules": modules, "tables": tables}, sort_keys=True))
"""


@dataclass(frozen=True)
class Target:
    """One platform's verification context. `remote` runs argv on the SUT; `request` is the GET probe."""
    platform: str
    host: str
    port: int
    manifest: dict
    settings: dict
    remote: object
    request: object = ap.request


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _setting(target, key):
    _require(key in target.settings, f"{target.platform}: config missing {key}")
    return target.settings[key]


def _require_canonical(manifest):
    """The campaign verifies only the canonical record set, so a fixture of any other size is refused."""
    total = sum(table["rows"] for table in manifest["tables"].values())
    _require(total == CANONICAL_RECORD_COUNT,
             f"fixture holds {total} records; the canonical set holds {CANONICAL_RECORD_COUNT}")


def target_for(platform, config, remote, *, request=ap.request):
    """The endpoint is the approved LAN origin: a private address and an approved unprivileged port."""
    port = lr.SUT_PORTS[platform]
    _require(port in config["approved_ports"], f"{platform}: endpoint port is not approved")
    manifest = dataset.verify(config["dataset"])
    _require_canonical(manifest)
    return Target(platform, lp.private_lan_address(config["lan_ip"]), port, manifest,
                  config["platforms"][platform], remote, request)


def verifier_for(platform, config, remote):
    """The lifecycle's callable(platform). A mismatch raises ValueError and stops the platform."""
    def verify(name):
        _require(name == platform, f"verifier for {platform} was called for {name}")
        verify_platform(target_for(platform, config, remote))
    return verify


def verify_platform(target):
    SCANS[target.platform](target)
    _check_ordinary_user(target, _credentials(target))


# --- persisted content -------------------------------------------------------------------------------

RUXBASE_SCAN_MODULES = ("dataset", "seed_ruxbase")
APPWRITE_SCAN_MODULES = ("competitor_fixtures", "dataset", "seed_appwrite")


def _scan_ruxbase(target):
    argv = ["python3", "-c", RUXBASE_SCAN_SCRIPT, _setting(target, "bench_dir"), _setting(target, "admin_env"),
            str(target.port), target.host, str(SCAN_DEADLINE_SECONDS)]
    _check_digests(target, _sut_json(target, argv, RUXBASE_SCAN_MODULES)["tables"])


def _scan_trailbase(target):
    argv = ["python3", "-c", TRAILBASE_SCAN_SCRIPT, _setting(target, "bench_dir"),
            _setting(target, "db_path"), _setting(target, "auth_map")]
    out = _sut_json(target, argv, SQLITE_SCAN_MODULES)
    _require(set(out["tables"]) == set(dataset.TABLES), "trailbase scan did not cover every table")


def _scan_supabase(target):
    argv = ["python3", "-c", SUPABASE_SCAN_SCRIPT, _setting(target, "bench_dir"),
            _setting(target, "auth_map"), SUPABASE_DB_CONTAINER]
    out = _sut_json(target, argv, SQL_SCAN_MODULES)
    _require(set(out["tables"]) == set(dataset.TABLES), "supabase scan did not cover every table")


def _scan_appwrite(target):
    argv = ["python3", "-c", APPWRITE_SCAN_SCRIPT, _setting(target, "bench_dir"), _setting(target, "key_file"),
            str(target.port), target.host, _setting(target, "project"), str(SCAN_DEADLINE_SECONDS)]
    _check_digests(target, _sut_json(target, argv, APPWRITE_SCAN_MODULES)["tables"])


def _check_digests(target, tables):
    """The SUT already compared each digest with the manifest; the Mac repeats the comparison on what came back."""
    _require(set(tables) == set(dataset.TABLES), f"{target.platform} scan did not cover every table")
    for name in dataset.TABLES:
        _require(tables[name] == target.manifest["tables"][name], f"{target.platform}: {name} digest mismatch")


def _sut_json(target, argv, modules):
    """Run a SUT scan with the manifest on stdin. Refuses output from a SUT copy that differs from this checkout."""
    out = json.loads(target.remote(argv, json.dumps(target.manifest, sort_keys=True)))
    expected = {name: _local_sha256(f"{name}.py") for name in modules}
    _require(out.get("modules") == expected, f"{target.platform}: SUT scan modules differ from this checkout")
    return out


def _local_sha256(filename):
    return hashlib.sha256((REPO / filename).read_bytes()).hexdigest()


# --- ordinary-user authorization ---------------------------------------------------------------------

def _credentials(target):
    args = SimpleNamespace(platform=target.platform, users_file=_setting(target, "users_file"),
                           user_email=target.settings.get("user_email", lr.DEFAULT_USER_EMAIL),
                           env_file=target.settings.get("env_file"), project=target.settings.get("project"),
                           host=target.host)
    return lr.platform_env(args, target.remote)


def _headers(platform, credentials, *, authorized):
    headers = {"Accept": "application/json"}
    token = credentials.get("BENCH_USER_TOKEN") if authorized else None
    if platform == "supabase":
        anon = credentials["BENCH_SUPABASE_ANON_KEY"]
        headers.update(apikey=anon, Authorization="Bearer " + (token or anon))
    elif platform == "appwrite":
        headers.update({"X-Appwrite-Project": credentials["BENCH_APPWRITE_PROJECT"], "Origin": "http://localhost"})
        if token:
            headers["X-Appwrite-JWT"] = token
    elif token:
        headers["Authorization"] = token if platform == "ruxbase" else "Bearer " + token  # ruxbase takes the raw token
    return headers


def _denied(platform, status, body):
    if status in DENIED_STATUSES:
        return True
    return platform == "supabase" and status == 200 and body == []


def _probe_records(target):
    user_id = dataset.record_id("u", VERIFY_TENANT * 2 + VERIFY_OWNER)
    expected = next((r for r in dataset.rows("users", target.manifest["post_count"], target.manifest["seed"])
                     if r["id"] == user_id), None)
    _require(expected is not None, "canonical verification user missing")
    plan = rb.plan(target.platform, LOOPBACK_PLACEHOLDER, target.manifest, VERIFY_TENANT, PLAN_RATE, PLAN_SECONDS)
    own = next((r for r in plan["records"] if r["expected"]["author_id"] == expected["id"]), None)
    _require(own is not None, "verification user owns no record in the plan")
    return own, plan["foreign"]


def _check_ordinary_user(target, credentials):
    origin = f"http://{target.host}:{target.port}"
    own, foreign = _probe_records(target)
    status, body, _ = target.request(origin, "GET", own["path"],
                                     _headers(target.platform, credentials, authorized=True))
    _require(status == 200 and ap.matching(target.platform, body, own["expected"]),
             "ordinary user's own record did not read back exactly")
    status, body, _ = target.request(origin, "GET", foreign["path"],
                                     _headers(target.platform, credentials, authorized=True))
    _require(_denied(target.platform, status, body), "ordinary user read another tenant's record")
    status, body, _ = target.request(origin, "GET", own["path"],
                                     _headers(target.platform, credentials, authorized=False))
    _require(_denied(target.platform, status, body), "anonymous request read a tenant record")


SCANS = {"ruxbase": _scan_ruxbase, "trailbase": _scan_trailbase,
         "supabase": _scan_supabase, "appwrite": _scan_appwrite}
