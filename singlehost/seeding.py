"""Provision the fixture quickly: concurrent API batches, or COPY for posts and comments.

Both modes start where fixtures.provision starts (a fresh running application on an empty
database), create the same collections, run the same authorization probes and compare the
stored content of every table with the manifest. seed_ruxbase.py stays the research path.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import http.client
from itertools import islice
from pathlib import Path
import secrets
import subprocess
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlencode

import dataset
import seed_ruxbase
from singlehost import fixtures, seeding_db, seeding_native
from singlehost.proc import StackError

MODES = ("native", "fast")
WORKERS = (1, 2, 4, 8)
BATCH_RANGE = (25, 500)
COPY_TABLES = ("posts", "comments")
# The engine hashes each password inside the batch transaction, one after the other. Small user
# batches let the workers hash in parallel and stay well inside the transaction time limit.
USER_BATCH = 10

Progress = Callable[[str, int, int], None]  # stage, records done, records total


def no_progress(stage: str, done: int, total: int) -> None:
    pass


@dataclass(frozen=True)
class SeedConfig:
    mode: str = "fast"
    workers: int = 4        # 1, 2, 4 or 8
    batch_size: int = 100   # 25..500, within the engine's batch settings

    def __post_init__(self) -> None:
        low, high = BATCH_RANGE
        if self.mode not in MODES:
            raise fixtures.FixtureError(f"the seeding mode must be one of {MODES}")
        if type(self.workers) is not int or self.workers not in WORKERS:
            raise fixtures.FixtureError(f"workers must be one of {WORKERS}")
        if type(self.batch_size) is not int or not low <= self.batch_size <= high:
            raise fixtures.FixtureError(f"the batch size must be from {low} to {high}")


@dataclass(frozen=True)
class _Run:
    stack: Any
    manifest: dict
    config: SeedConfig
    progress: Progress
    client: Any
    token: str
    port: int
    seconds: float
    timings: dict

    @contextmanager
    def timed(self, stage: str) -> Iterator[None]:
        started = time.monotonic()
        yield
        self.timings[stage] = self.timings.get(stage, 0.0) + time.monotonic() - started


def _set_batch(client: Any, token: str, max_requests: int) -> None:
    wanted = {**fixtures.BATCH_SETTINGS, "maxRequests": max_requests}
    applied = seed_ruxbase.ok(client, "PATCH", "/api/settings", token, {"batch": wanted})
    if any(applied.get("batch", {}).get(k) != v for k, v in wanted.items()):
        raise fixtures.FixtureError("the batch settings were not applied")


def _create_collections(client: Any, token: str) -> None:
    # Never delete or replace existing collections.
    for name in seed_ruxbase.NAMES.values():
        status, _ = client.request("GET", "/api/collections/" + name, token)
        seed_ruxbase.require(status == 404, "fresh benchmark collections required")
    ids: dict[str, str] = {}
    for table in dataset.TABLES:
        created = seed_ruxbase.ok(client, "POST", "/api/collections", token,
                                  seed_ruxbase.schema(table, ids))
        seed_ruxbase.require(created.get("name") == seed_ruxbase.NAMES[table]
                             and isinstance(created.get("id"), str) and created["id"],
                             "collection identity mismatch")
        ids[table] = created["id"]


def _bodies(run: _Run, table: str, passwords: dict[str, str]) -> Iterator[dict]:
    for row in seed_ruxbase.expected_rows(table, run.manifest):
        if table == "users":
            secret = passwords[row["id"]]
            yield {**row, "password": secret, "passwordConfirm": secret, "verified": True}
        else:
            yield row


def _insert_by_api(run: _Run, table: str, passwords: dict[str, str]) -> None:
    total = run.manifest["tables"][table]["rows"]
    with run.timed(table):
        seeding_native.insert_table(
            table, _bodies(run, table, passwords), url=seed_ruxbase.path_for(table),
            token=run.token, port=run.port, seconds=run.seconds, workers=run.config.workers,
            batch_size=min(USER_BATCH, run.config.batch_size) if table == "users"
            else run.config.batch_size,
            existing=lambda name, ids: seeding_db.existing_ids(run.stack,
                                                               seed_ruxbase.NAMES[name], ids),
            report=lambda done: run.progress(table, done, total))


def _columns(run: _Run, table: str) -> list[str]:
    return list(next(iter(seed_ruxbase.expected_rows(table, run.manifest))))


def _copy(run: _Run) -> None:
    by_name = {seed_ruxbase.NAMES[t]: t for t in COPY_TABLES}
    with run.timed("copy"):
        plan = []
        for name, table in by_name.items():
            columns = _columns(run, table)
            seeding_db.require_columns(run.stack, name, columns)
            plan.append((name, columns, seed_ruxbase.expected_rows(table, run.manifest)))
        seeding_db.copy_rows(
            run.stack, plan, timeout=run.seconds,
            report=lambda name, done: run.progress(
                by_name[name], done, run.manifest["tables"][by_name[name]]["rows"]))


def _verify_api(client: Any, manifest: dict, token: str, table: str) -> None:
    """The API's view: the exact total, and the first and last pages row by row."""
    count = manifest["tables"][table]["rows"]
    pages = sorted({1, max(1, -(-count // seed_ruxbase.PAGE))})
    for page in pages:
        query = urlencode({"page": page, "perPage": seed_ruxbase.PAGE, "sort": "id"})
        result = seed_ruxbase.ok(client, "GET", seed_ruxbase.path_for(table) + "?" + query, token)
        seed_ruxbase.require(result.get("totalItems") == count,
                             f"{table}: persisted count mismatch")
        start = (page - 1) * seed_ruxbase.PAGE
        wanted = list(islice(seed_ruxbase.expected_rows(table, manifest), start,
                             start + seed_ruxbase.PAGE))
        items = result.get("items")
        seed_ruxbase.require(isinstance(items, list) and len(items) == len(wanted)
                             and all(map(seed_ruxbase.same_row, items, wanted)),
                             f"{table}: persisted row mismatch")


def verify_contents(client: Any, stack: Any, manifest: dict, token: str) -> None:
    """Every row and every dataset field of every table, with JSON types, against the manifest."""
    for table in dataset.TABLES:
        columns = list(next(iter(seed_ruxbase.expected_rows(table, manifest))))
        digest = seeding_db.table_digest(stack, seed_ruxbase.NAMES[table], columns)
        seed_ruxbase.require(digest == manifest["tables"][table],
                             f"{table}: persisted digest mismatch")
        _verify_api(client, manifest, token, table)


def _seed(run: _Run, superuser: dict) -> dict:
    passwords = {r["id"]: secrets.token_urlsafe(24)
                 for r in seed_ruxbase.expected_rows("users", run.manifest)}
    with run.timed("collections"):
        _create_collections(run.client, run.token)
    for table in dataset.TABLES:
        if run.config.mode == "native" or table not in COPY_TABLES:
            _insert_by_api(run, table, passwords)
    if run.config.mode == "fast":
        _copy(run)
    with run.timed("probe"):
        seed_ruxbase.probe(run.client, run.manifest, passwords, run.token)
    with run.timed("verify"):  # After the probes: this is the state that is kept.
        verify_contents(run.client, run.stack, run.manifest, run.token)
    users = {r["id"]: {"email": r["email"], "password": passwords[r["id"]]}
             for r in seed_ruxbase.expected_rows("users", run.manifest)}
    return {"users": users, "superuser": superuser}


def _stats(run: _Run, started: float) -> dict:
    records = run.manifest["total_rows"]
    loading = sum(run.timings.get(stage, 0.0) for stage in (*dataset.TABLES, "copy"))
    timings = {**run.timings, "total": time.monotonic() - started}
    return {"mode": run.config.mode, "workers": run.config.workers,
            "batch_size": run.config.batch_size, "records": records,
            # Over the insert stages only; setup, probes and verification are in the timings.
            "records_per_second": round(records / max(loading, 1e-9), 1),
            "timings": {stage: round(value, 3) for stage, value in timings.items()}}


def provision(stack: Any, manifest: dict, work: Path, config: SeedConfig,
              progress: Progress = no_progress) -> dict[str, Any]:
    """Same precondition and credentials result as fixtures.provision: a fresh running
    application on an empty database. Returns {"users", "superuser", "stats"}.
    `work` is unused: no password is written to disk here."""
    started = time.monotonic()
    try:
        bootstrap = fixtures.new_superuser()
        stack.upsert_superuser(bootstrap["email"], bootstrap["password"])
        port, seconds = stack.app_port(), fixtures.setup_seconds(manifest["post_count"])
        client = seed_ruxbase.Client(port, seconds)
        superuser = fixtures.replace_password(client, bootstrap)
        # The same logins as the research path: the engine journals each of them.
        fixtures.enable_batch(client, superuser)
        token = seed_ruxbase.auth(client, "_superusers", superuser["email"], superuser["password"])
        default = fixtures.BATCH_SETTINGS["maxRequests"]
        if config.batch_size > default:
            _set_batch(client, token, config.batch_size)
        run = _Run(stack, manifest, config, progress, client, token, port, seconds,
                   {"setup": time.monotonic() - started})
        credentials = _seed(run, superuser)
        if config.batch_size > default:
            _set_batch(client, token, default)
        return {**credentials, "stats": _stats(run, started)}
    except seed_ruxbase.SeedError as exc:
        raise fixtures.FixtureError(f"seeding failed: {exc}") from exc
    except fixtures.FixtureError:
        raise
    except StackError as exc:  # Already safe to show: no paths, secrets or server output.
        raise fixtures.FixtureError(f"seeding failed: {exc}") from exc
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException,
            subprocess.SubprocessError) as exc:
        raise fixtures.FixtureError(f"seeding failed: {type(exc).__name__}") from exc
