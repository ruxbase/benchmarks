"""Verified fixture snapshots in the private cache.

A snapshot is reused only when every binding matches and the restored database reproduces the
recorded schema identity, table digests, indexes and sequence positions.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

from singlehost import database, fixtures
from singlehost.proc import StackError, private_dir, write_private_json
from singlehost.topology import POSTGRES_COMMAND

SCHEMA = 1
POSTS_TABLE = "public.bench_posts"
DUMP = "fixture.dump"
MANIFEST = "manifest.json"
KEY_LENGTH = 32
CHUNK = 1 << 20


class SnapshotError(StackError):
    pass


@dataclass(frozen=True)
class Snapshot:
    path: Path
    manifest: dict[str, Any]
    users: dict[str, Any]
    superuser: dict[str, str]

    @property
    def digest(self) -> str:
        return self.manifest["manifest_sha256"]

    @property
    def identity(self) -> dict[str, Any]:
        """What this arm's verified database really holds, for each of its measurement rows."""
        return {"dataset": self.manifest["state"]["tables"][POSTS_TABLE]["rows"],
                "fixture_digest": self.manifest["bindings"]["fixture_digest"]}


def file_digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            hasher.update(chunk)
    return hasher.hexdigest()


def bindings(*, source: dict, postgres_image: str, postgres_version: str, fixture_digest: str,
             scenarios: list[str], contract: str | None = None,
             mode: str = "native") -> dict[str, Any]:
    """Everything that decides the database content. No scenarios means the base fixture.

    With a contract fingerprint (compat.py) the engine revision is provenance, not identity.
    Without one, the form used before compatibility: only that exact revision matches.
    """
    engine = ({"contract": contract, "seeding_mode": mode} if contract else
              {"engine_revision": source["revision"], "engine_tree": source["tree"]})
    return {**engine, "postgres_image": postgres_image, "postgres_version": postgres_version,
            "postgres_command": list(POSTGRES_COMMAND),
            "fixture_version": fixtures.FIXTURE_VERSION, "fixture_digest": fixture_digest,
            "seeding_contract": fixtures.seeding_contract_digest(),
            "scenarios": sorted(scenarios),
            "prepare_code": fixtures.loadgen_digest() if scenarios else None}


def key_of(bound: dict) -> str:
    return fixtures.canonical_digest(bound)[:KEY_LENGTH]


def location(home: Path, bound: dict) -> Path:
    return home / "snapshots" / key_of(bound)


def _sealed(manifest: dict) -> dict:
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    return {**body, "manifest_sha256": fixtures.canonical_digest(body)}


def create(stack: Any, home: Path, bound: dict, credentials: dict,
           seeded_by: str | None = None, derived_from: str | None = None,
           cost: dict | None = None) -> Snapshot:
    """Dump the stopped application's database; visible in the cache only once complete."""
    target = location(home, bound)
    private_dir(target.parent)
    work = Path(tempfile.mkdtemp(prefix=".new-", dir=target.parent))
    try:
        database.clear_temporary(stack)
        state = database.content_state(stack)
        schema = database.schema_digest(stack)
        database.dump_to(stack, work / DUMP)
        write_private_json(work / fixtures.USERS_FILE, credentials["users"])
        write_private_json(work / fixtures.SUPERUSER_FILE, credentials["superuser"])
        files = {name: file_digest(work / name)
                 for name in (DUMP, fixtures.USERS_FILE, fixtures.SUPERUSER_FILE)}
        write_private_json(work / MANIFEST, _sealed(
            {"schema": SCHEMA, "bindings": bound, "schema_identity": schema, "state": state,
             "files": files, "seeded_by_revision": seeded_by or bound.get("engine_revision"),
             "derived_from": derived_from, "cost_seconds": cost or {}}))
        os.replace(work, target)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return load(home, bound)


def load(home: Path, bound: dict) -> Snapshot | None:
    """Return the verified snapshot, None when there is none, or raise when it is not intact."""
    path = location(home, bound)
    if not path.exists() and not path.is_symlink():
        return None
    remedy = f"; delete snapshots/{path.name} in the cache directory to provision again"
    try:
        if path.is_symlink():
            raise SnapshotError("the snapshot is a symbolic link" + remedy)
        manifest = json.loads((path / MANIFEST).read_text())
        if manifest != _sealed(manifest) or manifest["schema"] != SCHEMA:
            raise SnapshotError("the snapshot manifest is corrupted" + remedy)
        changed = sorted(k for k in bound.keys() | manifest["bindings"].keys()
                         if bound.get(k) != manifest["bindings"].get(k))
        if changed:
            raise SnapshotError(f"the snapshot was made for another {', '.join(changed)}" + remedy)
        if any(name != os.path.basename(name) or (path / name).is_symlink()
               for name in manifest["files"]):
            raise SnapshotError("the snapshot lists a file outside itself" + remedy)
        bad = [name for name, digest in manifest["files"].items()
               if file_digest(path / name) != digest]
        if bad:
            raise SnapshotError(f"the snapshot is corrupted ({', '.join(bad)})" + remedy)
        users = json.loads((path / fixtures.USERS_FILE).read_text())
        superuser = json.loads((path / fixtures.SUPERUSER_FILE).read_text())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SnapshotError("the snapshot is incomplete or unreadable" + remedy) from exc
    return Snapshot(path, manifest, users, superuser)


def restore(stack: Any, snapshot: Snapshot) -> None:
    """Restore into a new database and prove it is the recorded one."""
    database.restore_from(stack, snapshot.path / DUMP, snapshot.manifest["state"])
    if database.schema_digest(stack) != snapshot.manifest["schema_identity"]:
        raise SnapshotError("the restored schema does not match the snapshot")
    database.require_same(snapshot.manifest["state"], database.content_state(stack),
                          "the restored snapshot")
