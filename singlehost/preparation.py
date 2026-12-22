"""Bring one engine revision (an arm) to a verified template database."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import tempfile
from typing import Any, Callable, NamedTuple

from singlehost import cache, database, fixtures, snapshot
from singlehost import seeding as provisioning
from singlehost.proc import StackError
from singlehost.phases import Timed, untimed
from singlehost.topology import BASE_URL, Stack, Variant

STRICT_RLS_SCENARIO = "rules_rls"
AUTO_NATIVE_LIMIT = 25000  # Larger native seeds need an explicit --mode native.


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
        return snapshot.bindings(**self.common, scenarios=scenarios, contract=self.contract,
                                 mode=self.mode)


def _cached(home: Path, lookup: Lookup, scenarios: list[str]):
    """(prepared snapshot, base snapshot), either None. Snapshots made before contract
    fingerprints were native and belong to their exact revision only."""
    forms = [lookup.bound]
    if lookup.mode == "native":
        forms.append(lambda names: snapshot.bindings(**lookup.common, scenarios=names))
    for form in forms:
        ready = snapshot.load(home, form(scenarios))
        base = None if ready else snapshot.load(home, form([]))
        if ready or base:
            return ready, base
    return None, None


def has_base(home: Path, lookup: Lookup) -> bool:
    """Whether this arm needs no seeding."""
    return any(_cached(home, lookup, []))


def choose_mode(home: Path, lookups: list[dict[str, Lookup]], scenarios: list[str],
                seeding: Seeding, posts: int) -> str:
    """One seeding mode for every arm, so that no comparison mixes physical layouts.

    `lookups` holds, per arm, its lookup for each mode.
    """
    if seeding.requested in ("native", "fast"):
        wanted = [seeding.requested]
    else:
        wanted = ["fast", "native"]
        for mode in wanted:
            if all(any(_cached(home, arm[mode], scenarios)) for arm in lookups):
                return mode
        if seeding.requested == "cached":
            raise StackError("no verified cached dataset serves every revision; "
                             "seed it first or choose --mode auto")
    proven = all(arm["fast"].contract in seeding.proven_contracts for arm in lookups)
    mode = seeding.requested if seeding.requested != "auto" else ("fast" if proven else "native")
    missing = not all(any(_cached(home, arm[mode], scenarios)) for arm in lookups)
    if mode == "fast" and not proven and missing:
        raise StackError("fast seeding is not proven equivalent for this engine; use --mode native")
    if seeding.requested == "auto" and mode == "native" and missing and posts > AUTO_NATIVE_LIMIT:
        raise StackError(f"native seeding of {posts} posts is slow and is not started "
                         "automatically; pass --mode native to accept it")
    return mode


def _provision_base(stack: Stack, arm: Arm, manifest: dict, home: Path, lookup: Lookup,
                    seeding: Seeding, timed: Timed):
    """Seed an empty database, then keep the result."""
    cache.require_disk(home, manifest["post_count"])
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
                               {k: seeded[k] for k in ("users", "superuser")}, lookup.revision)
    return made, seeded.get("stats")


def _add_scenarios(stack: Stack, arm: Arm, base, manifest: dict, home: Path, lookup: Lookup,
                   scenarios: list[str], timed: Timed):
    """Derive the prepared snapshot from the base one, so new scenarios never need a reseed."""
    with timed("snapshot_restore"):
        snapshot.restore(stack, base)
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
                               {"users": base.users, "superuser": base.superuser}, lookup.revision)


def prepare_arm(stack: Stack, arm: Arm, *, manifest: dict, scenarios: list[str], home: Path,
                lookup: Lookup, seeding: Seeding, timed: Timed = untimed) -> Arm:
    """Reuse or create the snapshot, then always restore it: warm and cold runs start equal."""
    ready, base = _cached(home, lookup, scenarios)
    # "hit": nothing was seeded. `reused`: not even scenario preparation was needed.
    hit, prepared, stats = bool(ready or base), bool(ready), None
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
              "seeded_by_revision": ready.manifest.get("seeded_by_revision"),
              **({"stats": stats} if stats else {})}
    return replace(arm, snapshot=ready, reused=prepared, seeding=record)


def fresh_database(stack: Stack, arm: Arm) -> None:
    """Stop the application and replace its database with a verified copy of the arm's template."""
    stack.stop_app()
    database.reset(stack, arm.template, arm.snapshot.manifest["state"])
    fixtures.install_users(stack, arm.snapshot.users)
