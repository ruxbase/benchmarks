"""Which engine revisions may share seeded data.

The contract fingerprint is what a revision does on an empty install: database schema, applied
migrations, and the rows of every table (settings included) after the benchmark collections and
one record of each were created through the API, with random values reduced to their shape. It also
covers the PostgreSQL image and the seeding code. Equal fingerprints mean no difference was
observed this way; anything else, including a fingerprint that cannot be read, means the revision
gets its own seed. A difference that only shows on other records or later requests is not seen.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable

import dataset
import seed_ruxbase
from singlehost import database, fixtures
from singlehost.proc import StackError, private_dir, write_private_json

CONTRACT_VERSION = 3
PROBE_SECONDS = 300
EPOCH_FLOOR = 10 ** 9
PROBE_POSTS = 10000  # Only the first rows are used; any supported size has the same ones.
PROBE_ROWS = (("tenants", 1), ("users", 2), ("categories", 1), ("posts", 1), ("comments", 1))
PROBE_PASSWORD = "compat-probe-password"  # For a database that is dropped right after.
SEEDING_SOURCES = ("seeding.py", "seeding_native.py", "seeding_db.py")
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
BCRYPT = re.compile(r"^\$2[aby]\$\d\d\$")
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d")
BYTES = re.compile(r"^\\x[0-9a-f]+$")
EMAIL = re.compile(r"^\S+@\S+$")
RANDOM = re.compile(r"^[A-Za-z0-9_\-]{15,}$")


class CompatibilityError(StackError):
    pass


def normalize(value: Any) -> Any:
    """The shape of a stored value: ids, tokens, hashes and times differ between any two runs."""
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    if type(value) in (int, float) and value > EPOCH_FLOOR:
        return "<time>"  # Epoch seconds or finer, as in the applied-migration times.
    if not isinstance(value, str) or not value:
        return value
    if value[0] in "{[":
        try:
            return normalize(json.loads(value))
        except ValueError:
            pass
    if BCRYPT.match(value):
        return value[:7]  # The algorithm and cost, which decide what a login costs.
    for pattern, shape in ((TIMESTAMP, "<time>"), (BYTES, "<bytes>"), (EMAIL, "<email>"),
                           (RANDOM, "<random>")):
        if pattern.match(value):
            return shape
    return value


def _row_shape(table: str, row: dict) -> str:
    shape = normalize(row)
    if table == "public._params" and row.get("id") == "settings":
        value = row.get("value")  # Identical between installs: keep long names and large limits.
        shape = {**shape, "value": json.loads(value) if isinstance(value, str) else value}
    return json.dumps(shape, sort_keys=True)


def seeding_code_digest(root: Path = Path(__file__).parent) -> str:
    return fixtures.canonical_digest(
        [hashlib.sha256((root / name).read_bytes()).hexdigest() for name in SEEDING_SOURCES])


def read_contract(stack: Any) -> str:
    migrations: list[str] = []
    tables: dict[str, list[str]] = {}
    for table, row in database.table_rows(stack):
        if table == "public._migrations":
            migrations.append(row["file"])
        tables.setdefault(table, []).append(_row_shape(table, row))
    if not migrations or "public._collections" not in tables:
        raise CompatibilityError("the engine's schema contract could not be read")
    return fixtures.canonical_digest({
        "version": CONTRACT_VERSION, "schema": database.schema_digest(stack),
        "migrations": sorted(migrations), "seeding": seeding_code_digest(),
        "postgres_image": stack.settings["postgres_image"],
        "tables": {name: sorted(rows) for name, rows in tables.items()}})


def _probe_record(table: str, row: dict) -> dict:
    if table != "users":
        return row
    return {**row, "password": PROBE_PASSWORD, "passwordConfirm": PROBE_PASSWORD, "verified": True}


def probe(stack: Any, variant: Any,
          client_factory: Callable[..., Any] = seed_ruxbase.Client) -> str:
    """Boot the revision on an empty database, create the collections and a record of each."""
    stack.stop_app()
    database.recreate(stack, "template0")
    stack.start_app(variant)
    superuser = fixtures.new_superuser()  # The database is dropped by whatever comes next.
    stack.upsert_superuser(superuser["email"], superuser["password"])
    client = client_factory(stack.app_port(), PROBE_SECONDS)
    token = seed_ruxbase.auth(client, "_superusers", superuser["email"], superuser["password"])
    ids: dict[str, str] = {}
    for table in dataset.TABLES:
        created = seed_ruxbase.ok(client, "POST", "/api/collections", token,
                                  seed_ruxbase.schema(table, ids))
        ids[table] = created["id"]
    for table, count in PROBE_ROWS:
        rows = dataset.rows(table, PROBE_POSTS, fixtures.FIXTURE_SEED)
        for _, row in zip(range(count), rows):
            seed_ruxbase.ok(client, "POST", seed_ruxbase.path_for(table), token,
                            _probe_record(table, row))
    stack.stop_app()
    database.clear_temporary(stack)
    return read_contract(stack)


def fingerprint(stack: Any, variant: Any, source: dict, home: Path) -> str:
    """A commit never changes, so it is probed once per PostgreSQL image and seeding code."""
    key = fixtures.canonical_digest([CONTRACT_VERSION, source["revision"], source["tree"],
                                     stack.settings["postgres_image"], seeding_code_digest(),
                                     fixtures.seeding_contract_digest()])
    path = private_dir(home / "contracts") / f"{key}.json"
    try:
        stored = json.loads(path.read_text())["fingerprint"]
        if isinstance(stored, str) and FINGERPRINT.fullmatch(stored):
            return stored
    except (OSError, ValueError, KeyError, TypeError):
        pass  # Not probed yet, or unreadable: probe again.
    value = probe(stack, variant)
    write_private_json(path, {"revision": source["revision"], "fingerprint": value})
    return value
