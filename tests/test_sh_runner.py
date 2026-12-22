"""Trial execution, status classification, the open-loop path and orchestration with fakes."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from singlehost import fixtures, profiles, rate, rundir, runner, snapshot, topology, trials
from singlehost.proc import CommandError, CommandTimeout, StackError

TRIAL = {"trial_id": "t001-list-c10-r1", "scenario": "list", "concurrency": 10, "repetition": 1,
         "order": 1, "mutating": False, "app": "stock"}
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
        return trials.execute_trial(self.stack, {**PLAN, **plan}, TRIAL, MANIFEST, {}, remaining)

    def test_valid_trial_charges_its_measured_seconds(self):
        row, seconds = self.execute(result())
        self.assertEqual((row["status"], row["reasons"], seconds), ("VALID", [], 5))

    def test_spec_never_carries_administrator_credentials(self):
        self.execute(result())
        spec = json.loads(self.stack.specs[0])
        self.assertEqual(spec["options"], {})
        self.assertEqual((spec["duration_ms"], spec["warmup_ms"], spec["requests"]), (5000, 2000, 0))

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
        self.assertEqual(self.stack.timeouts, [2 + 20 + trials.COUNT_GRACE_SECONDS])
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

    def test_dropped_arrivals_make_the_trial_invalid(self):
        row = self.convert(self.summary(valid=990, iterations=990, dropped=10, within_slo=990,
                                        latency_ms={"count": 990, "p(50)": 1, "p(95)": 2, "p(99)": 3}))
        self.assertEqual(trials.classify(row), ("INVALID", ["dropped=10"]))

    def test_inconsistent_summary_is_rejected(self):
        with self.assertRaises(ValueError):
            self.convert(self.summary(iterations=1))


class RecordingStack:
    project, variant = "rbsh-0123456789ab", None

    def __init__(self, log):
        self.log = log

    def start_services(self, variant):
        pass

    def start_app(self, variant):
        self.log.append(("start", variant.image))

    def psql(self, sql, **kwargs):
        return "18.7\n"

    def containers(self):
        return {name: name[0] * 64 for name in ("app", "postgres", "loadgen")}


class FakeSampler:
    def __init__(self, containers, postgres_exec, **kwargs):
        pass

    def start(self):
        pass

    stop = start

    def record(self, trial_id, start, end, valid_ops):
        return {"trial_id": trial_id, "window": {"start_unix_ms": start, "end_unix_ms": end}}


class Orchestration(unittest.TestCase):
    """runner.run with every Docker-facing step replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.log, self.removed, self.check = [], [], {"status": "PASS", "detail": "", "checks": {}}
        self.outcome = lambda plan, trial: ({**result(trial), "status": "VALID", "reasons": []}, 5.0)

    def execute(self, plan, **options):
        facts = {"os": "linux", "arch": "arm64", "cpus": 64, "memory_bytes": 2 ** 40,
                 "kernel_release": "6", "docker_version": "29", "cgroup_version": "2",
                 "root_dir": "/x", "desktop": True}

        def prepare_arm(stack, arm, **kwargs):
            snap = snapshot.Snapshot(self.out, {"manifest_sha256": "d" * 64, "state": {}}, {},
                                     {"email": "a", "password": "b"})
            return runner.preparation.replace(arm, snapshot=snap, reused=True)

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
            (runner.preparation, "fresh_database"): lambda s, arm: self.log.append(("reset", arm.name)),
            (runner.fixtures, "check"): lambda stack, spec: self.check,
            (runner.trials, "execute_trial"): trial,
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

    def test_every_mutating_trial_starts_from_a_reset_and_reads_share_one(self):
        path = self.execute(profiles.compile_plan("quick"))
        rows = self.read(path, "measurements.jsonl")
        self.assertEqual([r["restored"] for r in rows], [True] + [False] * 5 + [True] * 6)

    def test_read_after_a_mutation_is_reset(self):
        plan = profiles.compile_plan("extended", scenarios=["create", "list", "sort"])
        rows = self.read(self.execute(plan), "measurements.jsonl")
        self.assertEqual([r["restored"] for r in rows], [True, True, False])

    def test_unusable_trials_use_budget_but_are_not_measured_time(self):
        self.outcome = lambda plan, trial: (trials.unmeasured(plan, trial, "TIMEOUT", ["x"])
                                            | {"started_unix_ms": 1, "ended_unix_ms": 2}, 50.0)
        manifest = self.read(self.execute(profiles.compile_plan("quick")), "manifest.json")
        self.assertEqual((manifest["timings"]["measured_seconds"],
                          manifest["timings"]["unusable_seconds"]), (0.0, 300.0))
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
        path = next((self.out / "runs").iterdir())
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
