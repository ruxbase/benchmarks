"""List, check and prune the snapshot cache without exposing what it holds.

Nothing here returns credentials, file content or absolute paths. Symbolic links are never
followed. Pruning removes only incomplete or corrupt entries; a valid one goes only when named.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import stat
from typing import Any

from singlehost import fixtures, redact
from singlehost.proc import StackError, host_lock
from singlehost.snapshot import DUMP, MANIFEST, POSTS_TABLE, file_digest

ROOT_NAME = "snapshots"
TEMPORARY_PREFIX = ".new-"
REQUIRED_FILES = frozenset({DUMP, fixtures.USERS_FILE, fixtures.SUPERUSER_FILE})
# An estimate, not a measurement per size: the one observation is a 10,000-post cache with two
# snapshots and engine checkouts at about 260 MiB. The allowance is kept several times larger
# to leave room for the database and its template copies while seeding.
ESTIMATED_BASE_BYTES = 1 << 30
ESTIMATED_BYTES_PER_POST = 32 << 10


@dataclass(frozen=True)
class _Entry:
    path: Path
    status: str
    problem: str | None = None
    manifest: dict | None = None  # Only a manifest whose seal matched.
    removable: bool = True


def _root(home: Path) -> Path:
    root = home / ROOT_NAME
    if root.is_symlink():
        raise StackError("the snapshot directory must not be a symbolic link")
    return root


def _is_regular(path: Path) -> bool:
    return stat.S_ISREG(path.lstat().st_mode)


def _sealed_manifest(path: Path) -> dict | None:
    if not _is_regular(path / MANIFEST):
        return None
    manifest = json.loads((path / MANIFEST).read_text())
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    sealed = manifest.get("manifest_sha256") == fixtures.canonical_digest(body)
    return manifest if sealed else None


def _file_problem(path: Path, files: dict) -> str | None:
    if not REQUIRED_FILES <= files.keys():
        return "the manifest omits a required file"
    for name, digest in sorted(files.items()):
        if name != os.path.basename(name) or name in (".", ".."):
            return "the manifest lists a file outside the entry"
        if not _is_regular(path / name):
            return "a listed file is a link or not a regular file"
        if file_digest(path / name) != digest:
            return f"digest mismatch ({name})"
    return None


def _check(path: Path) -> _Entry:
    if path.is_symlink():
        return _Entry(path, "corrupt", "symbolic link", removable=False)
    if path.name.startswith(TEMPORARY_PREFIX):
        return _Entry(path, "incomplete", "incomplete")
    manifest = None
    try:
        manifest = _sealed_manifest(path)
        if manifest is None:
            return _Entry(path, "corrupt", "the manifest is damaged")
        problem = _file_problem(path, manifest["files"])
    except FileNotFoundError:
        return _Entry(path, "corrupt", "a file is missing", manifest)
    except OSError:
        # Unproven damage: a passing I/O or permission fault must not cost a good dataset.
        return _Entry(path, "corrupt", "unreadable", manifest, removable=False)
    except (ValueError, KeyError, TypeError, AttributeError):
        return _Entry(path, "corrupt", "the manifest is damaged", manifest)
    return _Entry(path, "corrupt" if problem else "ok", problem, manifest)


def _scan(home: Path) -> list[_Entry]:
    root = _root(home)
    if not root.is_dir():
        return []
    paths = [p for p in sorted(root.iterdir())
             if p.is_symlink() or (p.is_dir() and (not p.name.startswith(".")
                                                  or p.name.startswith(TEMPORARY_PREFIX)))]
    return [_check(p) for p in paths]


def _size(path: Path) -> int:
    """Bytes of the regular files of one entry. Links are neither followed nor counted."""
    if path.is_symlink():
        return 0
    total = 0
    for directory, _, names in os.walk(path, followlinks=False):
        for name in names:
            try:
                info = os.lstat(os.path.join(directory, name))
            except FileNotFoundError:
                continue  # A seed in progress renames and removes its temporary files.
            total += info.st_size if stat.S_ISREG(info.st_mode) else 0
    return total


def _created(entry: _Entry) -> int | None:
    recorded = (entry.manifest or {}).get("created_unix")
    if isinstance(recorded, int):
        return recorded
    source = entry.path / MANIFEST if entry.manifest else entry.path
    try:
        return int(source.lstat().st_mtime)
    except OSError:
        return None


def _bindings(entry: _Entry) -> dict[str, Any]:
    found = (entry.manifest or {}).get("bindings")
    return found if isinstance(found, dict) else {}


def _dataset(entry: _Entry) -> int | None:
    try:
        rows = (entry.manifest or {})["state"]["tables"][POSTS_TABLE]["rows"]
    except (KeyError, TypeError):
        return None
    return rows if isinstance(rows, int) else None


def _describe(entry: _Entry) -> dict[str, Any]:
    bound, manifest = _bindings(entry), entry.manifest
    return redact.scrub_value({
        "key": entry.path.name,
        "dataset": _dataset(entry),
        "revision": (manifest or {}).get("seeded_by_revision") or bound.get("engine_revision"),
        "mode": bound.get("seeding_mode", "native") if manifest else None,
        "scenarios": bound.get("scenarios"),
        "size_bytes": _size(entry.path),
        "created_unix": _created(entry),
        "status": entry.status})


def list_entries(home: Path) -> list[dict]:
    return [_describe(entry) for entry in _scan(home)]


def inspect(home: Path, dataset: int) -> list[dict]:
    """Entries holding that many posts, with what they are bound to."""
    return [{**_describe(e), "bindings": redact.scrub_value(_bindings(e))}
            for e in _scan(home) if _dataset(e) == dataset]


def verify(home: Path, dataset: int | None = None) -> list[dict]:
    """An entry whose size cannot be read is only reported when no size is asked for."""
    return [redact.scrub_value({"key": e.path.name, "ok": e.status == "ok",
                                "problem": e.problem})
            for e in _scan(home) if dataset is None or _dataset(e) == dataset]


def _prune(home: Path, dry_run: bool) -> list[dict]:
    results = []
    for entry in _scan(home):
        if entry.status == "ok" or not entry.removable:
            continue
        size = _size(entry.path)
        if not dry_run:
            try:
                shutil.rmtree(entry.path)  # Removes links inside, never their targets.
            except OSError:
                raise StackError("a cache entry could not be removed") from None
        results.append(redact.scrub_value({"key": entry.path.name, "status": entry.status,
                                           "size_bytes": size, "removed": not dry_run}))
    return results


def prune(home: Path, dry_run: bool = True) -> list[dict]:
    """Remove incomplete and corrupt entries. Linked and unreadable ones are left in place.

    A real removal takes the host lock, as a seed in progress looks incomplete."""
    if dry_run:
        return _prune(home, True)
    with host_lock():
        return _prune(home, False)


def _base_key(entry: _Entry) -> str:
    return (entry.manifest or {}).get("derived_from") or entry.path.name


def invalidate(home: Path, key: str, dry_run: bool = True) -> list[dict]:
    """Discard a dataset so that it is seeded again: the named entry, the base it was prepared
    from, and everything else prepared from that base."""
    with host_lock():
        entries = _scan(home)
        named = next((e for e in entries if e.path.name == key and e.removable), None)
        if named is None:
            raise StackError("no removable cache entry has that key")
        family = [e for e in entries if e.removable and _base_key(e) == _base_key(named)]
        results = []
        for entry in family:
            results.append(redact.scrub_value({"key": entry.path.name, "status": entry.status,
                                               "size_bytes": _size(entry.path),
                                               "removed": not dry_run}))
            if not dry_run:
                try:
                    shutil.rmtree(entry.path)
                except OSError:
                    raise StackError("a cache entry could not be removed") from None
    return results


def estimated_bytes(posts: int) -> int:
    """Free space to ask for before seeding. A deliberately generous estimate."""
    return ESTIMATED_BASE_BYTES + posts * ESTIMATED_BYTES_PER_POST


def require_disk(home: Path, posts: int) -> None:
    existing = next(p for p in (home, *home.parents) if p.exists())
    free = shutil.disk_usage(existing).free
    needed = estimated_bytes(posts)
    if free < needed:
        raise StackError(f"not enough free disk space to seed {posts} posts: an estimated "
                         f"{needed >> 20} MiB is needed, {free >> 20} MiB is free")
