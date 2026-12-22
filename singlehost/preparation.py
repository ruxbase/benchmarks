"""Bring one engine revision (an arm) to a verified template database."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
import tempfile
from typing import Any

from singlehost import database, fixtures, snapshot
from singlehost.phases import Timed
from singlehost.topology import BASE_URL, Stack, Variant

STRICT_RLS_SCENARIO = "rules_rls"


@dataclass(frozen=True)
class Arm:
    name: str
    source: dict[str, Any]
    variant: Variant
    goext_image: str | None
    template: str
    snapshot: snapshot.Snapshot | None = None
    reused: bool = False

    def variant_for(self, trial: dict) -> Variant:
        if trial["app"] == "goext":
            return Variant(self.goext_image)
        return Variant(self.variant.image, js_hooks=trial["scenario"].startswith("ext_js"),
                       strict_rls=trial["scenario"] == STRICT_RLS_SCENARIO)


def _untimed(name: str) -> nullcontext:
    return nullcontext()


def _provision_base(stack: Stack, arm: Arm, manifest: dict, home: Path, bound: dict,
                    timed: Timed):
    """Seed through the API into an empty database, then keep the result."""
    with timed("provision_seed"):
        stack.stop_app()
        database.recreate(stack, "template0")
        stack.start_app(arm.variant)
        with tempfile.TemporaryDirectory(dir=stack.directory) as work:
            credentials = fixtures.provision(stack, manifest, Path(work))
        stack.stop_app()
    with timed("snapshot_create"):
        return snapshot.create(stack, home, bound, credentials)


def _add_scenarios(stack: Stack, arm: Arm, base, manifest: dict, home: Path, bound: dict,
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
        return snapshot.create(stack, home, bound,
                               {"users": base.users, "superuser": base.superuser})


def prepare_arm(stack: Stack, arm: Arm, *, manifest: dict, scenarios: list[str], home: Path,
                postgres_version: str, timed: Timed = _untimed) -> Arm:
    """Reuse or create the snapshot, then always restore it: warm and cold runs start equal."""
    common = {"source": arm.source, "postgres_image": stack.settings["postgres_image"],
              "postgres_version": postgres_version,
              "fixture_digest": fixtures.canonical_digest(manifest)}
    bound = snapshot.bindings(**common, scenarios=scenarios)
    ready = snapshot.load(home, bound)
    reused = ready is not None
    if ready is None:
        base_bound = snapshot.bindings(**common, scenarios=[])
        base = (snapshot.load(home, base_bound)
                or _provision_base(stack, arm, manifest, home, base_bound, timed))
        ready = _add_scenarios(stack, arm, base, manifest, home, bound, scenarios, timed)
    stack.stop_app()
    with timed("snapshot_restore"):
        snapshot.restore(stack, ready)
    with timed("template_save"):
        database.save_template(stack, arm.template)
    return replace(arm, snapshot=ready, reused=reused)


def fresh_database(stack: Stack, arm: Arm) -> None:
    """Stop the application and replace its database with a verified copy of the arm's template."""
    stack.stop_app()
    database.reset(stack, arm.template, arm.snapshot.manifest["state"])
    fixtures.install_users(stack, arm.snapshot.users)
