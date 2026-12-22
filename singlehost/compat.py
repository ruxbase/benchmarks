"""Which engine revisions may share seeded data.

The contract fingerprint is what a revision creates on an empty install with the empty benchmark
collections: database schema, applied migrations and collection definitions. Equal fingerprints
mean the same stored form; anything else, including a fingerprint that cannot be read, means the
revision gets its own seed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import dataset
import seed_ruxbase
from singlehost import database, fixtures
from singlehost.proc import StackError, private_dir, write_private_json

CONTRACT_VERSION = 1
PROBE_SECONDS = 300
VOLATILE = ("created", "updated")
CONTRACT_SQL = """\\echo ::migrations
SELECT json_build_object('file', file) FROM _migrations ORDER BY file;
\\echo ::collections
SELECT to_jsonb(c) FROM _collections c ORDER BY name;
"""


class CompatibilityError(StackError):
    pass


def _without_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_secrets(v) for k, v in value.items() if k != "secret"}
    if isinstance(value, list):
        return [_without_secrets(v) for v in value]
    return value


def read_contract(stack: Any) -> str:
    sections: dict[str, list] = {"migrations": [], "collections": []}
    name = None
    for line in stack.psql(CONTRACT_SQL).splitlines():
        if line.startswith("::"):
            name = line[2:]
        elif name in sections and line.strip():
            sections[name].append(json.loads(line))
    if not all(sections.values()):
        raise CompatibilityError("the engine's schema contract could not be read")
    collections = [{k: v for k, v in _without_secrets(c).items() if k not in VOLATILE}
                   for c in sections["collections"]]
    return fixtures.canonical_digest({
        "version": CONTRACT_VERSION, "schema": database.schema_digest(stack),
        "migrations": [m["file"] for m in sections["migrations"]], "collections": collections})


def probe(stack: Any, variant: Any,
          client_factory: Callable[..., Any] = seed_ruxbase.Client) -> str:
    """Boot the revision on an empty database, create the empty collections and read it."""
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
    stack.stop_app()
    return read_contract(stack)


def fingerprint(stack: Any, variant: Any, source: dict, home: Path) -> str:
    """A commit never changes, so its fingerprint is probed once per PostgreSQL image."""
    key = fixtures.canonical_digest([CONTRACT_VERSION, source["revision"], source["tree"],
                                     stack.settings["postgres_image"],
                                     fixtures.seeding_contract_digest()])
    path = private_dir(home / "contracts") / f"{key}.json"
    try:
        stored = json.loads(path.read_text())["fingerprint"]
        if isinstance(stored, str) and len(stored) == 64:
            return stored
    except (OSError, ValueError, KeyError, TypeError):
        pass  # Not probed yet, or unreadable: probe again.
    value = probe(stack, variant)
    write_private_json(path, {"revision": source["revision"], "fingerprint": value})
    return value
