"""Run a compiled plan on one disposable stack and leave a complete evidence directory."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import signal
import sys
import threading
import time
from typing import Any, Iterator

from singlehost import (cache, cache_stats, cleanup, compat, doctor, fixtures, images, limits, preparation, profiles,
                        rate, rundir, source, topology, trials)
from singlehost.phases import Timed, timer, untimed
from singlehost.proc import StackError, cache_home, host_lock
from singlehost import progress

SINGLE = "single"
NOT_MEASURED = "NOT_MEASURED"
MIB = 1024 ** 2


class RunError(StackError):
    pass


def _arm_name(trial: dict) -> str:
    return trial.get("arm") or SINGLE


def check_capacity(facts: dict, resources: dict) -> None:
    cpus = sum(s["cpus"] for s in resources.values())
    memory = sum(s["memory_mib"] for s in resources.values()) * MIB
    if (facts["cpus"] or 0) < cpus or (facts["memory_bytes"] or 0) < memory:
        raise RunError("this host is smaller than the resource profile; choose a smaller one")
    if facts["cgroup_version"] != "2":
        raise RunError("cgroup v2 is required to verify the resource limits")


@contextmanager
def _terminate_cleanly() -> Iterator[None]:
    """Let SIGTERM unwind through the same cleanup as Ctrl-C."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def interrupt(*_: Any) -> None:
        raise KeyboardInterrupt
    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


class Session:
    """State of one run. The steps are called in order by run()."""

    def __init__(self, plan: dict, options: dict, home: Path) -> None:
        self.plan, self.options, self.home = plan, options, home
        self.started = time.monotonic()
        self.facts = doctor.docker_facts()
        check_capacity(self.facts, plan["resource_profile"])
        self.sources = self._resolve_sources()
        self.postgres_image = source.postgres_image(
            options.get("postgres"), profiles.load_config()["images"]["postgres"])
        self.manifest = fixtures.build_manifest(
            plan["dataset"], plan.get("fixture_seed", fixtures.FIXTURE_SEED))
        if plan["model"] == "rate":
            for name in plan["workloads"]:  # Refuse before building anything.
                rate.build_plan(name, self.manifest, plan["rate"], plan["duration_seconds"])
        self.checks = rundir.new_checks()
        self.checks["source_verified"] = {"status": "PASS", "detail": "commit and tree resolved"}
        # A phase appears once it starts; a phase that was never reached is absent, not zero.
        self.timings = {"budget_charged_seconds": 0.0,
                        "snapshot_reused": False}
        self.timed = timer(self.timings)
        self.after: dict[str, float] = {}  # Work after the evidence is written: report, cleanup.
        self.environment = self._base_environment()
        self.arms: dict[str, preparation.Arm] = {}
        self.seeding: dict[str, dict] = {}
        self.refused: dict[tuple[str, str], tuple[str, str]] = {}
        self.rows: list[dict] = []
        self.current_arm: str | None = None  # None: the database must be replaced before use
        self.verified_app: str | None = None
        self.stack: topology.Stack | None = None

    def _resolve_sources(self) -> dict[str, dict]:
        plan, options = self.plan, self.options
        common = {"checkout": options.get("checkout"), "source_lock": options.get("source_lock"),
                  "home": self.home}
        if plan.get("arms"):
            wanted = plan["arms"]
        else:
            wanted = {SINGLE: plan["source"]["revision"]}
        # The plan names every commit, so a run never substitutes another one, such as a
        # checkout's HEAD or the lock.
        resolved = {name: source.resolve(rev, **common) for name, rev in wanted.items()}
        if any(resolved[name]["revision"] != rev for name, rev in wanted.items()):
            raise RunError("the resolved source is not the planned revision")
        return resolved

    def _base_environment(self) -> dict[str, Any]:
        facts = self.facts
        return {"arch": facts["arch"], "kernel_release": facts["kernel_release"],
                "docker_version": facts["docker_version"], "cpus": facts["cpus"],
                "memory_bytes": facts["memory_bytes"], "disk_type": doctor.host_disk_type(facts),
                "emulated": False, "images": {}, "limits": {}, "postgres_version": NOT_MEASURED,
                "docker_in_vm": facts["desktop"]}

    # --- setup ---------------------------------------------------------------------------------

    def build(self) -> None:
        with self.timed("build"):
            self._build()

    def _build(self) -> None:
        k6 = rate.K6_IMAGE if self.plan["model"] == "rate" else None
        project = topology.new_project()
        self.stack = topology.create_stack(
            self.home, project=project, loadgen_image=f"{project}-loadgen:local",
            postgres_image=self.postgres_image, k6_image=k6,
            resources=self.plan["resource_profile"])
        named = {"postgres": images.pull(self.postgres_image),
                 "loadgen": images.build_loadgen(project)}
        if k6:
            named["k6"] = images.pull(k6)
        needs_goext = any(t["app"] == "goext" for t in self.plan["trials"])
        for name, src in self.sources.items():
            suffix = "" if name == SINGLE else f"_{name}"
            app = named[f"app{suffix}"] = images.build_app(project, src)
            goext = images.build_goext(project, src) if needs_goext else None
            if goext:
                named[f"goext{suffix}"] = goext
            self.arms[name] = preparation.Arm(name, src, topology.Variant(app), goext,
                                              f"rbsh_template_{name}")
        self.environment["images"] = images.verify_native(named, self.facts["arch"])
        self.checks["native_architecture"] = {"status": "PASS", "detail": self.facts["arch"]}

    def prepare(self) -> None:
        with self.timed("service_start"):
            self.stack.start_services(next(iter(self.arms.values())).variant)
        with self.timed("compatibility_probe"):
            lookups = self._lookups()
        with self.timed("provision"):
            self._provision(lookups)

    def _seeding(self) -> preparation.Seeding:
        options = self.options
        return preparation.Seeding(
            requested=options.get("mode", "auto"),
            proven_contracts=tuple(profiles.load_config().get("fast_seed_contracts", ())),
            workers=options.get("workers") or preparation.Seeding.workers,
            batch_size=options.get("batch_size") or preparation.Seeding.batch_size,
            progress=progress.printer())

    def _lookups(self) -> dict[str, dict[str, preparation.Lookup]]:
        """Per arm and seeding mode, what its cached data would be keyed by."""
        version = self.stack.psql("SHOW server_version;").strip()
        self.environment["postgres_version"] = version
        common = {"postgres_image": self.stack.settings["postgres_image"],
                  "postgres_version": version,
                  "fixture_digest": fixtures.canonical_digest(self.manifest)}
        found = {}
        for name, arm in self.arms.items():
            contract = compat.fingerprint(self.stack, arm.variant, arm.source, self.home)
            found[name] = {mode: preparation.Lookup(mode, {**common, "source": arm.source},
                                                    contract, arm.source["revision"])
                           for mode in ("native", "fast")}
        return found

    def _provision(self, lookups: dict) -> None:
        seeding, scenarios = self._seeding(), self.plan["workloads"]
        mode, reason = preparation.choose_mode(self.home, list(lookups.values()), scenarios,
                                               seeding, self.plan["dataset"])
        for name, found in lookups.items():
            cached = "hit" if preparation.has_base(self.home, found[mode]) else "miss"
            progress.note(f"{name}: requested={seeding.requested} mode={mode} cache={cached} "
                          f"contract={found[mode].contract[:12]} workers={seeding.workers} "
                          f"batch={seeding.batch_size} reason={reason}")
        self._require_disk(lookups, mode)
        with self._provisioning_limits(lookups, mode):
            for name, arm in self.arms.items():
                self.arms[name] = preparation.prepare_arm(
                    self.stack, arm, manifest=self.manifest, scenarios=scenarios, home=self.home,
                    lookup=lookups[name][mode], seeding=seeding, timed=self.timed)
        self.seeding = {name: {**arm.seeding, "requested": seeding.requested, "reason": reason}
                        for name, arm in self.arms.items() if arm.seeding}
        self._record_cache_use()
        self.checks["snapshot_restored"] = {"status": "PASS",
                                            "detail": "schema and content digests match"}
        self.timings["snapshot_reused"] = all(arm.reused for arm in self.arms.values())

    def _record_cache_use(self) -> None:
        summary = cache_stats.summarize(list(self.seeding.values()))
        cache_stats.record(self.home, summary)
        self.timings["seeding_cache"] = summary
        progress.note(f"cache: {summary['hits']}/{summary['lookups']} hits, about "
                      f"{summary['time_saved_seconds']:.0f} s of seeding and preparation avoided"
                      + (f", {summary['hits_of_unknown_cost']} of unknown cost"
                         if summary["hits_of_unknown_cost"] else ""))

    def _require_disk(self, lookups: dict, mode: str) -> None:
        """Before anything is written: the cache, and Docker's data when it is a local path."""
        posts = self.plan["dataset"] * len(lookups)
        if all(preparation.is_prepared(self.home, arm[mode], self.plan["workloads"])
               for arm in lookups.values()):
            return
        cache.require_disk(self.home, posts)
        docker_root = Path(self.facts.get("root_dir") or "")
        if docker_root.is_absolute() and docker_root.exists():
            cache.require_disk(docker_root, posts)

    @contextmanager
    def _provisioning_limits(self, lookups: dict, mode: str) -> Iterator[None]:
        """Seed with larger limits when the host has them; always return to the run's limits
        before anything can be measured."""
        larger = profiles.load_config()["provision_resources"]
        seeds = not all(preparation.has_base(self.home, arm[mode]) for arm in lookups.values())
        busy = [larger["app"], larger["postgres"]]  # The load generator is idle while seeding.
        fits = (self.facts["cpus"] >= sum(s["cpus"] for s in busy)
                and self.facts["memory_bytes"] >= sum(s["memory_mib"] for s in busy) * MIB)
        if not (seeds and fits):
            yield
            return
        try:
            with self.timed("resource_change"):
                self.stack.use_resources(larger)
            yield
        except BaseException:
            # Nothing will be measured now; only a kept stack is worth restoring.
            if self.options.get("keep"):
                self._restore_limits_after_failure()
            raise
        with self.timed("resource_change"):
            self.stack.use_resources(self.plan["resource_profile"])

    def _restore_limits_after_failure(self) -> None:
        try:
            self.stack.use_resources(self.plan["resource_profile"])
        except Exception as exc:  # Must not replace the error being raised.
            progress.note(f"warning: the run limits were not restored: {type(exc).__name__}")

    def activate(self, arm: preparation.Arm, variant: topology.Variant,
                 timed: Timed) -> bool:
        """Make this arm the only running application; returns whether its state was reset."""
        restored = self.current_arm != arm.name
        if restored:
            self.current_arm = None
            with timed("database_reset"):
                preparation.fresh_database(self.stack, arm)
        with timed("app_restart"):
            self.stack.start_app(variant)
        containers = self.stack.containers()
        if containers["app"] != self.verified_app:
            self.environment["limits"] = limits.verify_limits(containers,
                                                              self.plan["resource_profile"])
            self.checks["effective_limits"] = {"status": "PASS",
                                               "detail": "docker inspect and cgroup files agree"}
            self.verified_app = containers["app"]
        self.current_arm = arm.name
        return restored

    def check_scenarios(self) -> None:
        """Untimed authorization and semantic probes; a scenario that fails is never timed."""
        with self.timed("check"):
            self._check_scenarios()

    def _check_scenarios(self) -> None:
        seen = {}
        for trial in self.plan["trials"]:
            arm = self.arms[_arm_name(trial)]
            seen[(arm.name, trial["scenario"])] = (arm, arm.variant_for(trial))
        ordered = sorted(seen.items(), key=lambda i: (i[0][0], i[1][1].image, i[1][1].js_hooks,
                                                        i[1][1].strict_rls))
        for (arm_name, scenario), (arm, variant) in ordered:
            self.activate(arm, variant, untimed)  # Part of the check phase, not of the trial resets.
            spec = fixtures.admin_spec([scenario], self.plan["dataset"], arm.snapshot.superuser,
                                       topology.BASE_URL, self.manifest["seed"])
            result = fixtures.check(self.stack, spec)
            detail = result["detail"] or "; ".join(
                f"{name}: {c['status']} {c['detail']}".strip()
                for name, c in result["checks"].items() if c["status"] != "PASS")
            label = scenario if arm_name == SINGLE else f"{arm_name}:{scenario}"
            self.checks[f"scenario:{label}"] = {"status": result["status"], "detail": detail}
            if result["status"] != "PASS":
                self.refused[(arm_name, scenario)] = (result["status"], detail)
        self.current_arm = None  # The probes write.

    # --- trials --------------------------------------------------------------------------------

    def _emit(self, run: rundir.RunDirectory, trial: dict, row: dict, restored: bool) -> None:
        warmup = "none" if self.plan["model"] == "rate" else "read_only"  # k6 path has none.
        snapshot = self.arms[_arm_name(trial)].snapshot if self.arms else None
        extra = {"repetition": trial["repetition"], "order": trial["order"],
                 "warmup": warmup, "restored": restored,
                 "duration_ms": self.plan["duration_seconds"] * 1000,
                 "warmup_ms": 0 if warmup == "none" else self.plan["warmup_seconds"] * 1000,
                 "resource_profile": self.plan["resource_profile_name"],
                 **(snapshot.identity if snapshot else {})}
        if trial.get("arm"):
            extra.update(arm=trial["arm"], revision=self.sources[trial["arm"]]["revision"])
        run.append("measurements.jsonl", {**row, **extra})
        self.rows.append(row)

    def _measure(self, trial: dict, arm: preparation.Arm,
                 remaining: float) -> tuple[dict, dict | None]:
        """Warm up, then bracket the run, and nothing else, with two synchronous samples."""
        from singlehost.sampler import Sampler
        containers = self.stack.containers()
        if "k6" in containers:  # The idle load generator did not produce this load.
            containers["loadgen"] = containers.pop("k6")
        database_id = containers["postgres"]
        sampler = Sampler(containers, lambda sql: self.stack.sample_query(database_id, sql),
                          limits={"loadgen": self.plan["resource_profile"]["loadgen"]["cpus"]})
        try:
            with self.timed("warmup"):
                prepared = trials.prepare_trial(self.stack, self.plan, trial, self.manifest,
                                                arm.snapshot.users)
        except StackError as exc:
            return trials.unmeasured(self.plan, trial, "FAILED", [f"warmup_failed: {exc}"]), None
        sampler.start()
        try:
            row, charged = trials.execute_trial(self.stack, self.plan, trial, self.manifest,
                                                prepared, remaining)
        finally:
            sampler.stop()
        self.timings["budget_charged_seconds"] += charged
        if prepared.warmup:
            row = {**row, "warmup_result": prepared.warmup}
        is_measured = type(row["valid_ops"]) is int
        end = max(row["ended_unix_ms"], row["started_unix_ms"] + 1)
        key = "measured_seconds" if is_measured else "unusable_seconds"
        self.timings[key] = self.timings.get(key, 0.0) + (
            row["elapsed_ns"] / trials.NANO if is_measured
            else (end - row["started_unix_ms"]) / 1000)
        resources = sampler.record(trial["trial_id"], row["started_unix_ms"], end,
                                   row["valid_ops"] if is_measured else 0)
        return trials.apply_resources(row, resources), resources

    def run_trials(self, run: rundir.RunDirectory) -> bool:
        """Follow the predeclared order; returns False when the budget stopped the run."""
        for trial in self.plan["trials"]:
            arm = self.arms[_arm_name(trial)]
            refusal = self.refused.get((arm.name, trial["scenario"]))
            if refusal:
                status = "UNSUPPORTED" if refusal[0] == "UNSUPPORTED" else "FAILED"
                reasons = [f"scenario_check: {refusal[1]}"]
                self._emit(run, trial, trials.unmeasured(self.plan, trial, status, reasons), False)
                continue
            remaining = self.plan["max_measured_seconds"] - self.timings["budget_charged_seconds"]
            if remaining <= 0 or self.plan["duration_seconds"] > remaining:
                return False
            # Every trial starts from a reset copy and a restarted process, reads included:
            # otherwise later cells would run on caches that earlier ones filled.
            self.current_arm = None
            with self.timed("reset"):
                restored = self.activate(arm, arm.variant_for(trial), self.timed)
            row, resources = self._measure(trial, arm, remaining)
            self._emit(run, trial, row, restored)
            if resources:
                run.append("resources.jsonl", resources)
        return True

    def record_unrun(self, run: rundir.RunDirectory, reason: str) -> None:
        for trial in self.plan["trials"][len(self.rows):]:
            self._emit(run, trial, trials.unmeasured(self.plan, trial, "FAILED", [reason]), False)

    # --- evidence ------------------------------------------------------------------------------

    def _per_arm(self, value: Any) -> Any:
        values = {name: value(name) for name in self.sources}
        return values[SINGLE] if SINGLE in values else values

    def write_evidence(self, run: rundir.RunDirectory, stop_reason: str | None) -> None:
        untimed = any(row["status"] in ("FAILED", "TIMEOUT") for row in self.rows)
        self.checks["measurements"] = rundir.check_measurements(self.rows,
                                                                len(self.plan["trials"]))
        snapshots = {name: arm.snapshot.digest if arm.snapshot else NOT_MEASURED
                     for name, arm in self.arms.items()}
        plan = dict(self.plan)
        if self.options.get("thresholds"):
            plan["thresholds"] = self.options["thresholds"]  # The report compares with these.
        manifest = {
            "schema": 1, "run_id": run.run_id, "profile": self.plan["profile"],
            "status": "INCOMPLETE" if stop_reason or untimed else "COMPLETE",
            "ranked_ready": False, "production_certified": False,
            "workload_contract": self.plan["workload_contract"],
            "source": self._per_arm(lambda n: {k: self.sources[n][k] for k in ("revision", "tree")}),
            "dataset": {"posts": self.plan["dataset"], "seed": self.manifest["seed"],
                        "fixture_digest": fixtures.canonical_digest(self.manifest),
                        "snapshot_digest": self._per_arm(
                            lambda n: snapshots.get(n, NOT_MEASURED))},
            "resource_profile": self.plan["resource_profile"], "plan": plan,
            "seeding": self.seeding,
            "timings": {**self.timings, "total_seconds": time.monotonic() - self.started},
        }
        if stop_reason:
            manifest["stop_reason"] = stop_reason
        run.write_json("manifest.json", manifest)
        run.write_json("environment.json", self.environment)
        run.write_json("validation.json", rundir.validation(self.checks))

    def remove_stack(self) -> None:
        if self.stack and not self.options.get("keep"):
            cleanup.remove_project(self.stack.project, home=self.home)


def _setup(session: Session) -> None:
    session.build()
    session.prepare()


def _execute(session: Session, run: rundir.RunDirectory) -> str | None:
    """Run everything; returns why the run stopped early, or None."""
    _setup(session)
    session.check_scenarios()
    finished = session.run_trials(run)
    session.checks["trial_resets"] = {"status": "PASS",
                                      "detail": "every reset reproduced the snapshot digests"}
    return None if finished else "measured_time_budget"


def _finish(session: Session, run: rundir.RunDirectory, reason: str | None) -> None:
    from singlehost import report
    if reason:
        session.record_unrun(run, f"not_run: {reason}")
    session.write_evidence(run, reason)
    with timer(session.after)("report"):
        report.write_reports(run.path)


def _write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def _write_after_timings(session: Session, path: Path) -> None:
    """Beside the run or snapshot directory: these phases end after its checksums are written.
    Auxiliary, so a failure to write it never replaces the run's result or its error."""
    total = time.monotonic() - session.started
    record = {**session.after, "total_wall_seconds": total}
    if path.parent.name == "snapshots":
        # `seed` writes no manifest to hold these.
        record = {**session.timings, "seeding": session.seeding, **record}
    try:
        _write_text(path.with_name(path.name + ".timing.json"), json.dumps(record) + "\n")
    except OSError as exc:
        print(f"warning: the timing file was not written: {type(exc).__name__}", file=sys.stderr)


def run(plan: dict, options: dict | None = None) -> Path:
    """Execute the plan and return the run directory (the snapshot directory for seed_only)."""
    with _terminate_cleanly(), host_lock():
        return _run_locked(plan, options or {})


def _run_locked(plan: dict, options: dict) -> Path:
    session = Session(plan, options, cache_home())
    written = None  # The directory the timing file goes beside.
    try:
        if options.get("seed_only"):
            _setup(session)
            written = next(iter(session.arms.values())).snapshot.path
            return written
        evidence = rundir.RunDirectory(options.get("output") or "results/single-host")
        written = evidence.path
        try:
            reason = _execute(session, evidence)
        except BaseException as exc:
            _finish(session, evidence, f"aborted: {rundir.safe_reason(exc)}")
            raise
        _finish(session, evidence, reason)
        return evidence.path
    finally:
        try:
            with timer(session.after)("cleanup"):
                session.remove_stack()
        finally:
            if written:
                _write_after_timings(session, written)
