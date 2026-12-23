"""Bring one engine revision (an arm) to a verified template database."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, NamedTuple

from singlehost import cache, cache_stats, database, fixtures, snapshot
from singlehost import seeding as provisioning
from singlehost.proc import StackError
from singlehost.phases import Timed, untimed
from singlehost.topology import BASE_URL, Stack, Variant

STRICT_RLS_SCENARIO = "rules_rls"
AUTO_LIMITS = {"native": 25000, "fast": 100000}  # Larger seeds need an explicit --mode.


def no_progress(stage: str, done: int, total: int) -> None:
    return None


@dataclass(frozen=True)
class Arm:
    name: str
    source: dict[str, Any]
    variant: Variant
    goext_image: str | None
    template: str
    snapshot: snapshot.Snapshot | None = None
    reused: bool = False
    seeding: dict[str, Any] | None = None

    def variant_for(self, trial: dict) -> Variant:
        if trial["app"] == "goext":
            return Variant(self.goext_image)
        return Variant(self.variant.image, js_hooks=trial["scenario"].startswith("ext_js"),
                       strict_rls=trial["scenario"] == STRICT_RLS_SCENARIO)


@dataclass(frozen=True)
class Seeding:
    """How this run may obtain its data."""
    requested: str = "auto"  # auto, native, fast or cached
    proven_contracts: tuple[str, ...] = ()  # Fingerprints with demonstrated fast equivalence.
    workers: int = 4
    batch_size: int = 100
    progress: Callable[[str, int, int], None] = no_progress


class Lookup(NamedTuple):
    mode: str
    common: dict[str, Any]
    contract: str
    revision: str

    def bound(self, scenarios: list[str]) -> dict[str, Any]:
        """Only the base data is shared between revisions: the fingerprint probe does not see
        what preparing scenarios stores, so prepared data stays with its revision."""
        found = snapshot.bindings(**self.common, scenarios=scenarios, contract=self.contract,
                                  mode=self.mode)
        return {**found, "prepared_by_revision": self.revision} if scenarios else found


def _cached(home: Path, lookup: Lookup, scenarios: list[str]):
    """(prepared snapshot, base snapshot), either None."""
    ready = snapshot.load(home, lookup.bound(scenarios))
    return ready, None if ready else snapshot.load(home, lookup.bound([]))


def has_base(home: Path, lookup: Lookup) -> bool:
    """Whether this arm needs no seeding."""
    return any(_cached(home, lookup, []))


def is_prepared(home: Path, lookup: Lookup, scenarios: list[str]) -> bool:
    """Whether nothing new has to be written to the cache for this arm."""
    return _cached(home, lookup, scenarios)[0] is not None


def choose_mode(home: Path, lookups: list[dict[str, Lookup]], scenarios: list[str],
                seeding: Seeding, posts: int) -> tuple[str, str]:
    """(mode, why): one seeding mode for every arm, so no comparison mixes physical layouts.

    `lookups` holds, per arm, its lookup for each mode. Fast data, cached or not, is used only
    while every arm's contract is listed as proven.
    """
    def complete(mode: str) -> bool:
        return all(any(_cached(home, arm[mode], scenarios)) for arm in lookups)

    proven = all(arm["fast"].contract in seeding.proven_contracts for arm in lookups)
    if seeding.requested == "fast" and not proven:
        raise StackError("fast seeding is not proven equivalent for this engine; use --mode native")
    if seeding.requested in ("native", "fast"):
        return seeding.requested, "requested with --mode"
    for mode in ("fast", "native") if proven else ("native",):
        if complete(mode):
            return mode, "a verified cached dataset serves every revision"
    if seeding.requested == "cached":
        raise StackError("no verified cached dataset serves every revision; "
                         "seed it first or choose --mode auto")
    mode = "fast" if proven else "native"
    if posts > AUTO_LIMITS[mode]:
        raise StackError(f"{mode} seeding of {posts} posts is not started automatically; "
                         f"pass --mode {mode} to accept it")
    why = "proven for every revision" if proven else "fast is not proven for every revision"
    return mode, f"not every revision has cached data; {why}"


def _provision_base(stack: Stack, arm: Arm, manifest: dict, home: Path, lookup: Lookup,
                    seeding: Seeding, timed: Timed):
    """Seed an empty database, then keep the result."""
    cache.require_disk(home, manifest["post_count"])
    started = time.monotonic()
    with timed("provision_seed"):
        stack.stop_app()
        database.recreate(stack, "template0")
        stack.start_app(arm.variant)
        config = provisioning.SeedConfig(lookup.mode, seeding.workers, seeding.batch_size)
        with tempfile.TemporaryDirectory(dir=stack.directory) as work:
            seeded = provisioning.provision(stack, manifest, Path(work), config, seeding.progress)
        stack.stop_app()
    with timed("snapshot_create"):
        made = snapshot.create(stack, home, lookup.bound([]),
                               {k: seeded[k] for k in ("users", "superuser")}, lookup.revision,
                               cost={"seed": round(time.monotonic() - started, 1)})
    return made, seeded.get("stats")


def _add_scenarios(stack: Stack, arm: Arm, base, manifest: dict, home: Path, lookup: Lookup,
                   scenarios: list[str], timed: Timed):
    """Derive the prepared snapshot from the base one, so new scenarios never need a reseed."""
    with timed("snapshot_restore"):
        snapshot.restore(stack, base)
    started = time.monotonic()
    # `prepare` records the mode in the database; `run` refuses rules_rls without that record.
    strict = STRICT_RLS_SCENARIO in scenarios
    with timed("prepare_scenarios"):
        stack.start_app(replace(arm.variant, strict_rls=strict))
        fixtures.install_users(stack, base.users)
        fixtures.prepare(stack, fixtures.admin_spec(scenarios, manifest["post_count"],
                                                    base.superuser, BASE_URL, manifest["seed"]))
        stack.stop_app()
    with timed("snapshot_create"):
        return snapshot.create(stack, home, lookup.bound(scenarios),
                               {"users": base.users, "superuser": base.superuser},
                               base.manifest.get("seeded_by_revision"), base.path.name,
                               cost={**base.manifest.get("cost_seconds", {}),
                                     "prepare": round(time.monotonic() - started, 1)})


def prepare_arm(stack: Stack, arm: Arm, *, manifest: dict, scenarios: list[str], home: Path,
                lookup: Lookup, seeding: Seeding, timed: Timed = untimed) -> Arm:
    """Reuse or create the snapshot, then always restore it: warm and cold runs start equal."""
    ready, base = _cached(home, lookup, scenarios)
    # "hit": nothing was seeded. `reused`: not even scenario preparation was needed.
    hit, prepared, stats = bool(ready or base), bool(ready), None
    avoided = cache_stats.saved((ready or base).manifest, prepared=prepared) if hit else 0.0
    if ready is None:
        if base is None:
            base, stats = _provision_base(stack, arm, manifest, home, lookup, seeding, timed)
        ready = _add_scenarios(stack, arm, base, manifest, home, lookup, scenarios, timed)
    stack.stop_app()
    with timed("snapshot_restore"):
        snapshot.restore(stack, ready)
    with timed("template_save"):
        database.save_template(stack, arm.template)
    record = {"mode": lookup.mode, "cache": "hit" if hit else "miss", "contract": lookup.contract,
              "time_saved_seconds": avoided,
              "seeded_by_revision": ready.manifest.get("seeded_by_revision"),
              **({"stats": stats} if stats else {})}
    return replace(arm, snapshot=ready, reused=prepared, seeding=record)


def fresh_database(stack: Stack, arm: Arm) -> None:
    """Stop the application and replace its database with a verified copy of the arm's template."""
    stack.stop_app()
    database.reset(stack, arm.template, arm.snapshot.manifest["state"])
    fixtures.install_users(stack, arm.snapshot.users)
