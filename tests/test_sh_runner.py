"""Trial execution, status classification, the open-loop path and orchestration with fakes."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from singlehost import fixtures, proc, profiles, rate, rundir, runner, snapshot, trials
from singlehost.proc import CommandError, CommandTimeout, StackError

TRIAL = {"trial_id": "t001-list-c10-r1", "scenario": "list", "concurrency": 10, "repetition": 1,
         "order": 1, "mutating": False, "app": "stock"}
WARMUP = {"schema": 1, "trial_id": TRIAL["trial_id"], "valid_ops": 9, "timeouts": 1,
          "error_samples": ["GET post: timeout"]}
PLAN = {"model": "duration", "duration_seconds": 5, "warmup_seconds": 2, "requests": 0,
        "dataset": 10000, "seed": 42}
MANIFEST = {"seed": 42}


def result(trial=TRIAL, model="duration", seconds=5, **changes):
    value = {"schema": 1, "trial_id": trial["trial_id"], "scenario": trial["scenario"],
             "model": model, "concurrency": trial["concurrency"], "started_unix_ms": 1000,
             "ended_unix_ms": 1000 + seconds * 1000, "elapsed_ns": seconds * 10 ** 9,
             **{k: 7 for k in ("attempted", "completed", "successful", "valid_ops")},
             **{k: 0 for k in trials.MUST_BE_ZERO}, "latency": {"count": 7},
             "capacity_exhausted": False, "histogram": None}
    return {**value, **changes}


class FakeStack:
    def __init__(self, answer):
        self.answer, self.restarted, self.timeouts = answer, [], []
        self.specs = []

    def exec(self, service, *command, stdin=None, timeout=None, **kwargs):
        self.timeouts.append(timeout)
        self.specs.append(stdin)
        if isinstance(self.answer, Exception):
            raise self.answer
        return json.dumps(self.answer)

    def restart(self, service):
        self.restarted.append(service)


class ExecuteTrial(unittest.TestCase):
    def execute(self, answer, remaining=300, **plan):
        self.stack = FakeStack(answer)
        return trials.execute_trial(self.stack, {**PLAN, **plan}, TRIAL, MANIFEST,
                                    trials.Prepared(), remaining)

    def test_valid_trial_charges_its_measured_seconds(self):
        row, seconds = self.execute(result())
        self.assertEqual((row["status"], row["reasons"], seconds), ("VALID", [], 5))

    def test_spec_never_carries_administrator_credentials(self):
        self.execute(result())
        spec = json.loads(self.stack.specs[0])
        self.assertEqual(spec["options"], {})
        self.assertEqual((spec["duration_ms"], spec["warmup_ms"], spec["requests"]), (5000, 0, 0))

    def test_in_flight_operations_do_not_use_up_the_budget(self):
        row, charged = self.execute(result(elapsed_ns=5_400_000_000), remaining=5)
        self.assertEqual((row["status"], charged), ("VALID", 5))
        self.assertEqual(self.stack.timeouts, [5 + trials.GRACE_SECONDS])

    def prepare(self, answer):
        self.stack = FakeStack(answer)
        return trials.prepare_trial(self.stack, PLAN, TRIAL, MANIFEST, {})

    def test_warmup_is_a_separate_command_whose_errors_are_kept(self):
        self.assertEqual(self.prepare(WARMUP).warmup, WARMUP)
        self.assertEqual(json.loads(self.stack.specs[0])["warmup_ms"], 2000)

    def test_failed_warmup_is_an_error(self):
        for answer in (CommandError("warm-up", 2), [], {**WARMUP, "trial_id": "x"}, CommandTimeout("t")):
            with self.assertRaises(StackError):
                self.prepare(answer)
        self.assertEqual(self.stack.restarted, ["loadgen"])

    def test_realtime_clients_follow_the_concurrency_label(self):
        trial = {**TRIAL, "scenario": "realtime", "concurrency": 50}
        self.assertEqual(trials.build_spec(PLAN, trial, 42)["options"],
                         {"clients": 50, "rate": 20, "events": 100})

    def test_reconnect_scenario_without_reconnects_is_invalid(self):
        counts = {"missing": 0, "duplicates": 0, "unexpected": 0}
        for reconnects, expected in ((0, ("INVALID", ["realtime_no_reconnects"])), (3, ("VALID", []))):
            row = result(scenario="realtime_reconnect", realtime={**counts, "reconnects": reconnects})
            self.assertEqual(trials.classify(row), expected)

    def resources(self, saturated=False, steal=0):
        return {"window": {"start_unix_ms": 0, "end_unix_ms": 5000}, "generator_saturated": saturated,
                "interval": {"start_unix_ms": 0, "end_unix_ms": 10000}, "host": {"steal_us": steal}}

    def test_saturated_generator_or_host_steal_invalidates_the_trial(self):
        row = {**result(), "status": "VALID", "reasons": []}
        for resources, reason in ((self.resources(True), "generator_saturated"),
                                  (self.resources(steal=200_001), "host_steal=2.0%")):
            judged = trials.apply_resources(row, resources)
            self.assertEqual(judged["status"], "INVALID")
            self.assertIn(reason, judged["reasons"][0])
        for resources in (self.resources(steal=200_000), self.resources("NOT_MEASURED", "NOT_MEASURED")):
            self.assertEqual(trials.apply_resources(row, resources)["status"], "VALID")
        failed = {**row, "status": "FAILED"}
        self.assertEqual(trials.apply_resources(failed, self.resources(True)), failed)

    def test_any_error_or_wrong_body_is_invalid(self):
        for name in trials.MUST_BE_ZERO:
            row, _ = self.execute(result(**{name: 1}))
            self.assertEqual((row["status"], row["reasons"]), ("INVALID", [f"{name}=1"]))

    def test_exhausted_and_empty_trials_are_invalid(self):
        self.assertEqual(self.execute(result(capacity_exhausted=True))[0]["status"], "INVALID")
        empty = result(valid_ops=0, successful=0, latency={"count": 0})
        self.assertIn("no_valid_operations", self.execute(empty)[0]["reasons"])

    def test_lost_realtime_events_are_invalid(self):
        row, _ = self.execute(result(realtime={"missing": 2, "duplicates": 0, "unexpected": 0}))
        self.assertEqual(row["reasons"], ["realtime_missing=2"])

    def test_timeout_is_recorded_and_the_generator_is_killed(self):
        row, _ = self.execute(CommandTimeout("x"))
        self.assertEqual((row["status"], row["valid_ops"]), ("TIMEOUT", "NOT_MEASURED"))
        self.assertGreater(row["ended_unix_ms"], row["started_unix_ms"])
        self.assertEqual(self.stack.restarted, ["loadgen"])

    def test_a_hung_trial_is_charged_the_time_it_really_used(self):
        class Clock:
            now = 0.0

            def monotonic(self):
                self.now += 39.0
                return self.now

            def time(self):
                return 1_000.0

        stack = FakeStack(CommandTimeout("trial timed out"))
        plan = {"model": "duration", "duration_seconds": 8, "requests": 0, "warmup_seconds": 2}
        with patch.object(trials, "_generate", side_effect=CommandTimeout("trial timed out")):
            row, charged = trials.execute_trial(stack, plan, TRIAL, {}, None, 300, clock=Clock())
        self.assertEqual((row["status"], charged), ("TIMEOUT", 39.0))

    def test_crash_and_unusable_results_are_failures(self):
        for answer in (CommandError("load generator", 2, "secret"), [], result(trial_id="other"),
                       result(valid_ops=8, successful=8), result(elapsed_ns=0),
                       result(latency={"count": 1}), {**result(), "dropped": None}):
            row, _ = self.execute(answer)
            self.assertEqual(row["status"], "FAILED")
            self.assertNotIn("secret", json.dumps(row))

    def test_count_model_is_bounded_by_the_remaining_budget(self):
        row, _ = self.execute(result(model="count", seconds=30), remaining=20, model="count",
                              duration_seconds=0, requests=7)
        self.assertEqual(self.stack.timeouts, [20 + trials.COUNT_GRACE_SECONDS])
        self.assertEqual((row["status"], row["reasons"]), ("INVALID", ["measured_budget_exceeded"]))
        self.assertEqual(json.loads(self.stack.specs[0])["requests"], 7)


class OpenLoop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = fixtures.build_manifest(10000)

    def summary(self, **changes):
        failures = dict.fromkeys(("semantic_mismatch", "transport_timeout", "transport_other",
                                  "http_429", "http_5xx", "http_other"), 0)
        return {"arrival_scheduler": "finite_flat_v1", "scenario_start_ms": 1000.4, "valid": 1000,
                "invalid": 0, "dropped": 0, "within_slo": 1000, "iterations": 1000,
                "failure_counts": failures,
                "latency_ms": {"count": 1000, "p(50)": 1.5, "p(95)": 2, "p(99)": 3}, **changes}

    def test_reuses_the_research_plan_with_the_private_origin(self):
        plan = rate.build_plan("read_one", self.manifest, 100, 10)
        self.assertEqual((plan["origin"], plan["mode"], plan["rate"]), ("http://app:8090", "read", 100))
        self.assertEqual(len(plan["records"]), 100)

    def test_unsupported_scenarios_rates_durations_and_datasets_are_refused(self):
        for args in (("list", 100, 10), ("read_one", 123, 10), ("read_one", 100, 5),
                     ("mixed_80_20", 100, 10)):
            with self.assertRaises(rate.RateError):
                rate.build_plan(args[0], self.manifest, *args[1:])
        with self.assertRaises(rate.RateError):
            rate.build_plan("read_one", {**self.manifest, "profile": "single-host-25000"}, 100, 10)

    def convert(self, summary):
        trial = {**TRIAL, "scenario": "read_one"}
        converted = rate.to_result(summary, rate.build_plan("read_one", self.manifest, 100, 10), trial)
        trials.check_result(converted, trial, "rate")
        return converted

    def test_summary_becomes_a_rate_record_without_invented_values(self):
        row = self.convert(self.summary())
        self.assertEqual((row["model"], row["valid_ops"], row["latency"]["p50_us"]), ("rate", 1000, 1500))
        self.assertIsNone(row["latency"]["p90_us"])
        self.assertIsNone(row["histogram"])
        self.assertEqual(trials.classify(row)[0], "VALID")
        self.assertIn("single-user, single-tenant", row["workload_note"])

    def test_sign_in_happens_before_the_run(self):
        stack = FakeStack(self.summary())
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(rate, "user_token", return_value="tok") as sign_in:
            stack.secrets_dir = Path(tmp)
            trial = {**TRIAL, "scenario": "read_one"}
            plan = {**PLAN, "model": "rate", "rate": 100, "duration_seconds": 10}
            prepared = trials.prepare_trial(stack, plan, trial, self.manifest, {})
            self.assertEqual((sign_in.call_count, stack.specs), (1, []))
            row, charged = trials.execute_trial(stack, plan, trial, self.manifest, prepared, 10)
        self.assertEqual((sign_in.call_count, row["status"], charged), (1, "VALID", 10))
        self.assertNotIn("tok", repr(prepared.open_loop).replace("token", ""))

    def test_dropped_arrivals_make_the_trial_invalid(self):
        row = self.convert(self.summary(valid=990, iterations=990, dropped=10, within_slo=990,
                                        latency_ms={"count": 990, "p(50)": 1, "p(95)": 2, "p(99)": 3}))
        self.assertEqual(trials.classify(row), ("INVALID", ["dropped=10"]))

    def test_inconsistent_summary_is_rejected(self):
        with self.assertRaises(ValueError):
            self.convert(self.summary(iterations=1))


class RecordingStack:
    project, variant = "rbsh-0123456789ab", None
    settings = {"postgres_image": "pg@sha256:1"}

    def __init__(self, log):
        self.log = log

    def start_services(self, variant):
        pass

    def start_app(self, variant):
        self.log.append(("start", variant.image))

    def use_resources(self, resources):
        self.log.append(("resources", resources["postgres"]["cpus"]))
        if getattr(self, "broken_restore", False) and resources["postgres"]["cpus"] == 3:
            raise RuntimeError("restore failed")

    def psql(self, sql, **kwargs):
        return "18.7\n"

    def containers(self):
        return {name: name[0] * 64 for name in ("app", "postgres", "loadgen")}


class FakeSampler:
    log, saturated = [], False

    def __init__(self, containers, postgres_exec, **kwargs):
        pass

    def start(self):
        self.log.append(("sample", "start"))

    def stop(self):
        self.log.append(("sample", "stop"))

    def record(self, trial_id, start, end, valid_ops):
        return {"trial_id": trial_id, "window": {"start_unix_ms": start, "end_unix_ms": end},
                "generator_saturated": self.saturated}


class Orchestration(unittest.TestCase):
    """runner.run with every Docker-facing step replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.log, self.removed, self.check = [], [], {"status": "PASS", "detail": "", "checks": {}}
        self.warmup = lambda trial: trials.Prepared(warmup=WARMUP)
        for target, name, value in ((proc, "HOST_LOCK", self.out / "host.lock"),
                                    (FakeSampler, "log", self.log), (FakeSampler, "saturated", False)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.outcome = lambda plan, trial: ({**result(trial), "status": "VALID", "reasons": []}, 5.0)
        self.prepare_error = None
        self.has_base = True

    def execute(self, plan, facts_cpus=64, **options):
        facts = {"os": "linux", "arch": "arm64", "cpus": facts_cpus, "memory_bytes": 2 ** 40,
                 "kernel_release": "6", "docker_version": "29", "cgroup_version": "2",
                 "root_dir": "/x", "desktop": True}

        def prepare_arm(stack, arm, **kwargs):
            if self.prepare_error:
                raise self.prepare_error
            snap = snapshot.Snapshot(self.out, {
                "manifest_sha256": "d" * 64, "bindings": {"fixture_digest": "f" * 64},
                "state": {"tables": {"public.bench_posts": {"rows": 10000}}}}, {},
                                     {"email": "a", "password": "b"})
            return runner.preparation.replace(arm, snapshot=snap, reused=True)

        def prepare_trial(stack, plan, trial, *args):
            self.log.append(("warmup", trial["trial_id"]))
            return self.warmup(trial)

        def trial(stack, plan, trial, *args):
            self.log.append(("trial", trial["trial_id"]))
            return self.outcome(plan, trial)
        replaced = {
            (runner, "cache_home"): lambda: self.out,
            (runner.doctor, "docker_facts"): lambda: facts,
            (runner.source, "resolve"): lambda rev, **k: {"revision": rev, "tree": "e" * 40,
                                                          "path": self.out},
            (runner.topology, "create_stack"): lambda *a, **k: RecordingStack(self.log),
            (runner.images, "pull"): lambda image: image,
            (runner.images, "build_loadgen"): lambda project: "loadgen",
            (runner.images, "build_goext"): lambda project, src: "goext",
            (runner.images, "build_app"): lambda project, src: "app-" + src["revision"][:1],
            (runner.images, "verify_native"): lambda named, arch: dict(named),
            (runner.limits, "verify_limits"): lambda *a: {"app": {"verified": True}},
            (runner.preparation, "prepare_arm"): prepare_arm,
            (runner.preparation, "choose_mode"): lambda *a: ("native", "test"),
            (runner.cache, "require_disk"): lambda *a: None,
            (runner.preparation, "has_base"): lambda *a: self.has_base,
            (runner.preparation, "is_prepared"): lambda *a: self.has_base,
            (runner.compat, "fingerprint"): lambda *a: "c" * 64,
            (runner.preparation, "fresh_database"): lambda s, arm: self.log.append(("reset", arm.name)),
            (runner.fixtures, "check"): lambda stack, spec: self.check,
            (runner.trials, "execute_trial"): trial,
            (runner.trials, "prepare_trial"): prepare_trial,
            (runner.cleanup, "remove_project"): lambda name, **k: self.removed.append(name),
            ("singlehost.sampler", "Sampler"): FakeSampler,
            ("singlehost.report", "write_reports"): lambda path: None,
        }
        with ExitStack() as stack:
            for (target, name), value in replaced.items():
                patcher = (patch(f"{target}.{name}", value) if isinstance(target, str)
                           else patch.object(target, name, value))
                stack.enter_context(patcher)
            return runner.run(plan, {"output": self.out / "runs", **options})

    def read(self, path, name):
        text = (path / name).read_text()
        return [json.loads(line) for line in text.splitlines()] if name.endswith("l") else json.loads(text)

    def test_complete_run_records_every_trial_and_cleans_up(self):
        path = self.execute(profiles.compile_plan("quick"))
        rows, manifest = self.read(path, "measurements.jsonl"), self.read(path, "manifest.json")
        self.assertEqual([r["order"] for r in rows], list(range(1, 13)))
        self.assertEqual(len(self.read(path, "resources.jsonl")), 12)
        self.assertEqual((manifest["status"], manifest["ranked_ready"]), ("COMPLETE", False))
        self.assertEqual(manifest["timings"]["measured_seconds"], 60)
        self.assertEqual(self.read(path, "validation.json")["status"], "PASS")
        self.assertEqual(self.removed, ["rbsh-0123456789ab"])

    def test_an_eight_cpu_host_seeds_with_the_larger_limits_then_restores_them(self):
        self.has_base = False
        self.execute(profiles.compile_plan("quick"), facts_cpus=8)
        self.assertEqual([e for e in self.log if e[0] == "resources"],
                         [("resources", 4), ("resources", 3)])

    def test_a_failed_seed_is_reported_as_itself_and_nothing_is_recreated_to_be_removed(self):
        self.has_base, self.prepare_error = False, StackError("seeding failed")
        with self.assertRaisesRegex(StackError, "^seeding failed$"):
            self.execute(profiles.compile_plan("quick"), facts_cpus=8)
        self.assertEqual([e for e in self.log if e[0] == "resources"], [("resources", 4)])

    def test_a_kept_stack_that_cannot_be_restored_still_reports_the_seed_failure(self):
        self.has_base, self.prepare_error = False, StackError("seeding failed")
        with patch.object(RecordingStack, "broken_restore", True, create=True), \
                self.assertRaisesRegex(StackError, "^seeding failed$"):
            self.execute(profiles.compile_plan("quick"), facts_cpus=8, keep=True)
        self.assertEqual([e for e in self.log if e[0] == "resources"],
                         [("resources", 4), ("resources", 3)])

    def test_wall_time_is_broken_down_by_phase(self):
        path = self.execute(profiles.compile_plan("quick"))
        timings = self.read(path, "manifest.json")["timings"]
        for name in ("build", "service_start", "provision", "check", "reset", "database_reset",
                     "app_restart", "warmup", "measured"):
            self.assertIn(f"{name}_seconds", timings)
        after = json.loads(path.with_name(path.name + ".timing.json").read_text())
        self.assertEqual(set(after), {"report_seconds", "cleanup_seconds", "total_wall_seconds"})

    def test_sidecar_failure_never_replaces_the_result_or_the_real_error(self):
        with patch.object(runner, "_write_text", side_effect=OSError("disk full")):
            path = self.execute(profiles.compile_plan("quick"))
            self.assertEqual(self.read(path, "manifest.json")["status"], "COMPLETE")

            def explode(plan, trial):
                raise StackError("engine died")
            self.outcome = explode
            with self.assertRaisesRegex(StackError, "engine died"):
                self.execute(profiles.compile_plan("quick"))

    def test_timing_file_survives_a_failed_cleanup(self):
        def fail(name):
            raise StackError("cleanup timed out")
        self.removed = type("Failing", (), {"append": staticmethod(fail)})()
        with self.assertRaisesRegex(StackError, "cleanup"):
            self.execute(profiles.compile_plan("quick"))
        self.assertEqual(len(list((self.out / "runs").glob("*.timing.json"))), 1)

    def test_aborted_run_shows_time_spent_and_no_zero_for_phases_never_reached(self):
        self.prepare_error = StackError("seeding failed")
        with self.assertRaisesRegex(StackError, "seeding"):
            self.execute(profiles.compile_plan("quick"))
        path = next(p for p in (self.out / "runs").iterdir() if p.is_dir())
        timings = self.read(path, "manifest.json")["timings"]
        self.assertGreater(timings["provision_seconds"], 0)
        for never_reached in ("check_seconds", "reset_seconds", "warmup_seconds",
                              "measured_seconds", "unusable_seconds"):
            self.assertNotIn(never_reached, timings)

    def test_every_trial_is_reset_restarted_and_warmed_before_the_first_sample(self):
        path = self.execute(profiles.compile_plan("quick"))
        self.assertTrue(all(r["restored"] for r in self.read(path, "measurements.jsonl")))
        first = self.log.index(("sample", "start")) - 3
        steps = [e[0] if e[0] != "sample" else e[1] for e in self.log[first:]]
        self.assertEqual(steps, ["reset", "start", "warmup", "start", "trial", "stop"] * 12)

    def test_warmup_errors_are_on_the_measurement_row(self):
        path = self.execute(profiles.compile_plan("quick"))
        self.assertEqual(self.read(path, "measurements.jsonl")[0]["warmup_result"], WARMUP)

    def test_failed_warmup_is_recorded_and_nothing_is_measured(self):
        def fail(trial):
            raise StackError("warm-up failed (exit 2)")
        self.warmup = fail
        path = self.execute(profiles.compile_plan("quick"))
        rows = self.read(path, "measurements.jsonl")
        self.assertEqual((rows[0]["status"], rows[0]["reasons"]),
                         ("FAILED", ["warmup_failed: warm-up failed (exit 2)"]))
        self.assertFalse([e for e in self.log if e[0] in ("trial", "sample")])

    def test_saturated_generator_is_recorded_as_invalid(self):
        with patch.object(FakeSampler, "saturated", True):
            path = self.execute(profiles.compile_plan("quick"))
        row = self.read(path, "measurements.jsonl")[0]
        self.assertEqual((row["status"], row["reasons"]), ("INVALID", ["generator_saturated"]))
        self.assertEqual(self.read(path, "validation.json")["status"], "FAIL")

    def test_rows_carry_the_identity_that_compare_checks(self):
        row = self.read(self.execute(profiles.compile_plan("quick")), "measurements.jsonl")[0]
        self.assertEqual({k: row[k] for k in ("dataset", "fixture_digest", "duration_ms",
                                              "warmup_ms", "resource_profile")},
                         {"dataset": 10000, "fixture_digest": "f" * 64, "duration_ms": 5000,
                          "warmup_ms": 2000, "resource_profile": "standard"})

    def test_manifest_and_plan_name_the_same_explicit_revision(self):
        locked = profiles.compile_plan("quick")["source"]["locked_revision"]
        plan = profiles.compile_plan("quick", revision=locked)
        manifest = self.read(self.execute(plan, checkout="/x"), "manifest.json")
        self.assertEqual(manifest["source"]["revision"], locked)
        self.assertEqual(manifest["plan"]["source"]["revision"], locked)

    def test_second_run_on_the_host_is_refused_before_it_starts(self):
        with proc.host_lock(), self.assertRaisesRegex(StackError, "active"):
            self.execute(profiles.compile_plan("quick"))
        self.assertEqual(self.log, [])

    def test_unusable_trials_use_budget_but_are_not_measured_time(self):
        self.outcome = lambda plan, trial: (trials.unmeasured(plan, trial, "TIMEOUT", ["x"])
                                            | {"started_unix_ms": 0, "ended_unix_ms": 50000}, 50.0)
        manifest = self.read(self.execute(profiles.compile_plan("quick")), "manifest.json")
        self.assertNotIn("measured_seconds", manifest["timings"])
        self.assertEqual(manifest["timings"]["unusable_seconds"], 300.0)
        self.assertEqual(manifest["stop_reason"], "measured_time_budget")

    def test_failed_trial_forces_a_reset(self):
        self.outcome = lambda plan, trial: ({**result(trial), "status": "INVALID", "reasons": ["x"]}, 5.0)
        path = self.execute(profiles.compile_plan("quick"))
        self.assertTrue(all(r["restored"] for r in self.read(path, "measurements.jsonl")))
        self.assertEqual(self.read(path, "validation.json")["status"], "FAIL")

    def test_budget_stops_the_run_and_lists_what_did_not_run(self):
        self.outcome = lambda plan, trial: ({**result(trial), "status": "VALID", "reasons": []}, 100.0)
        path = self.execute(profiles.compile_plan("quick"))
        rows, manifest = self.read(path, "measurements.jsonl"), self.read(path, "manifest.json")
        self.assertEqual((manifest["status"], manifest["stop_reason"]),
                         ("INCOMPLETE", "measured_time_budget"))
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows[-1]["reasons"], ["not_run: measured_time_budget"])

    def test_scenario_that_fails_its_check_is_never_timed(self):
        for status, expected in (("FAIL", "FAILED"), ("UNSUPPORTED", "UNSUPPORTED")):
            self.log.clear()
            self.check = {"status": status, "detail": "probe", "checks": {}}
            path = self.execute(profiles.compile_plan("quick"))
            self.assertFalse([e for e in self.log if e[0] == "trial"])
            self.assertEqual({r["status"] for r in self.read(path, "measurements.jsonl")}, {expected})

    def test_error_keeps_evidence_cleans_up_and_is_raised(self):
        def explode(plan, trial):
            raise StackError("the reset database does not match")
        self.outcome = explode
        with self.assertRaises(StackError):
            self.execute(profiles.compile_plan("quick"))
        path = next(p for p in (self.out / "runs").iterdir() if p.is_dir())
        self.assertEqual(self.read(path, "manifest.json")["status"], "INCOMPLETE")
        self.assertEqual(len(self.read(path, "measurements.jsonl")), 12)
        self.assertEqual(self.removed, ["rbsh-0123456789ab"])

    def test_keep_leaves_the_stack(self):
        self.execute(profiles.compile_plan("quick"), keep=True)
        self.assertEqual(self.removed, [])

    def test_comparison_follows_the_predeclared_order_with_one_active_arm(self):
        arms = {"baseline": "a" * 40, "candidate": "b" * 40}
        plan = profiles.compile_plan("quick", arms=arms)
        path = self.execute(plan, thresholds={"latency_pct": 7})
        rows, manifest = self.read(path, "measurements.jsonl"), self.read(path, "manifest.json")
        self.assertEqual([r["trial_id"] for r in rows], [t["trial_id"] for t in plan["trials"]])
        self.assertTrue(all(r["restored"] for r in rows), "paired trials must start equal")
        self.assertTrue(all(r["revision"] == arms[r["arm"]] for r in rows))
        self.assertEqual({n: s["revision"] for n, s in manifest["source"].items()}, arms)
        self.assertEqual(manifest["plan"]["thresholds"], {"latency_pct": 7})
        started = [e[1] for e in self.log if e[0] == "start"][-len(rows):]
        self.assertEqual(started, ["app-" + arms[t["arm"]][0] for t in plan["trials"]])

    def test_seed_only_returns_the_snapshot_and_runs_no_trial(self):
        self.assertEqual(self.execute(profiles.compile_plan("quick"), seed_only=True), self.out)
        self.assertFalse([e for e in self.log if e[0] == "trial"])


class Evidence(unittest.TestCase):
    def test_secrets_never_reach_the_run_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = rundir.RunDirectory(tmp)
            run.append("measurements.jsonl", {"reasons": ["postgres://u:hunter22@postgres/x"]})
            self.assertNotIn("hunter22", (run.path / "measurements.jsonl").read_text())

    def test_foreign_errors_are_reduced_to_their_class(self):
        self.assertEqual(rundir.safe_reason(OSError("/Users/someone/x")), "OSError")

    def test_small_host_is_refused(self):
        with self.assertRaises(runner.RunError):
            runner.check_capacity({"cpus": 1, "memory_bytes": 1, "cgroup_version": "2"},
                                  profiles.load_config()["resource_profiles"]["dev"])


if __name__ == "__main__":
    unittest.main()
