"""CLI validation, profile arithmetic and budget refusal. No Docker, no network."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from singlehost import cli, profiles


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class ProfileArithmetic(unittest.TestCase):
    def test_quick_is_12_trials_and_60_measured_seconds(self):
        plan = profiles.compile_plan("quick")
        self.assertEqual(len(plan["trials"]), 12)
        self.assertEqual(plan["measured_seconds"], 60)
        self.assertEqual(plan["dataset"], 10000)

    def test_standard_is_72_trials_and_576_measured_seconds(self):
        plan = profiles.compile_plan("standard")
        self.assertEqual(len(plan["trials"]), 72)
        self.assertEqual(plan["measured_seconds"], 576)
        self.assertEqual(plan["dataset"], 100000)
        self.assertEqual(plan["resource_profile"]["postgres"], {"cpus": 3, "memory_mib": 4096})

    def test_trial_ids_are_unique_and_order_is_sequential(self):
        trials = profiles.compile_plan("standard")["trials"]
        self.assertEqual(len({t["trial_id"] for t in trials}), 72)
        self.assertEqual([t["order"] for t in trials], list(range(1, 73)))

    def test_extended_requires_explicit_scenarios(self):
        with self.assertRaisesRegex(profiles.ConfigError, "scenario"):
            profiles.compile_plan("extended")

    def test_extended_does_not_expand_the_full_matrix_by_default(self):
        plan = profiles.compile_plan("extended", scenarios=["sort"])
        self.assertEqual(len(plan["trials"]), 1)

    def test_extended_rejects_unlisted_dataset_and_concurrency(self):
        for kwargs in ({"dataset": 12345}, {"concurrency": [3]}):
            with self.assertRaises(profiles.ConfigError):
                profiles.compile_plan("extended", scenarios=["sort"], **kwargs)

    def test_quick_and_standard_reject_overrides_of_their_identity(self):
        with self.assertRaises(profiles.ConfigError):
            profiles.compile_plan("standard", dataset=10000)


class Budget(unittest.TestCase):
    def test_plan_over_budget_is_refused(self):
        with self.assertRaisesRegex(profiles.ConfigError, "budget"):
            profiles.compile_plan("quick", max_measured_seconds=59)

    def test_budget_cannot_be_raised_above_the_profile_cap(self):
        with self.assertRaisesRegex(profiles.ConfigError, "cap"):
            profiles.compile_plan("quick", max_measured_seconds=301)


    def test_comparison_shares_the_profile_cap_between_its_arms(self):
        arms = {"baseline": "a" * 40, "candidate": "b" * 40}
        plan = profiles.compile_plan("quick", arms=arms, repetitions=2)
        self.assertEqual((plan["measured_seconds"], plan["max_measured_seconds"]), (240, 300))
        with self.assertRaisesRegex(profiles.ConfigError, "both arms"):
            profiles.compile_plan("quick", arms=arms, repetitions=3)
        with self.assertRaisesRegex(profiles.ConfigError, "cap of 300"):
            profiles.compile_plan("quick", arms=arms, max_measured_seconds=301)
        plan = profiles.compile_plan("standard", arms=arms)
        self.assertEqual((plan["measured_seconds"], plan["max_measured_seconds"]), (1152, 1500))
        plan = profiles.compile_plan("extended", arms=arms, scenarios=["sort"],
                                     max_measured_seconds=7200)
        self.assertEqual(plan["max_measured_seconds"], 7200)

    def test_explicit_zero_and_empty_values_are_errors(self):
        for option in ("--runs", "--dataset", "--requests", "--duration", "--rate",
                       "--max-measured-seconds", "--concurrency"):
            code, _, err = run_cli("plan", "--profile", "extended", "--scenario", "read_one",
                                   option, "0")
            self.assertEqual((code, "configuration error" in err), (2, True), option)
        for argv in (("--scenario", ","), ("--scenario", "read_one", "--concurrency", ",")):
            self.assertEqual(run_cli("plan", "--profile", "extended", *argv)[0], 2)


class TrialOrder(unittest.TestCase):
    ARMS = {"baseline": "a" * 40, "candidate": "b" * 40}

    def test_even_repetitions_reverse_the_concurrency_order(self):
        trials = profiles.compile_plan("standard")["trials"]
        for repetition, expected in ((1, [10, 50, 200]), (2, [200, 50, 10]), (3, [10, 50, 200])):
            levels = [t["concurrency"] for t in trials if t["repetition"] == repetition]
            self.assertEqual(levels, expected * 8)

    def test_arms_still_alternate_for_any_number_of_levels(self):
        for levels in ([10], [10, 50], [10, 50, 100], [1, 10, 50, 100]):
            plan = profiles.compile_plan("extended", arms=self.ARMS, repetitions=3,
                                         scenarios=["sort", "list"], concurrency=levels)
            first = {}
            for t in plan["trials"][::2]:
                first.setdefault((t["scenario"], t["concurrency"]), []).append(t["arm"])
            for arms in first.values():
                self.assertIn(arms, (["baseline", "candidate", "baseline"],
                                     ["candidate", "baseline", "candidate"]))


class Models(unittest.TestCase):
    def test_count_model(self):
        plan = profiles.compile_plan("extended", scenarios=["read_one"], requests=100,
                                     max_measured_seconds=60)
        self.assertEqual(plan["model"], "count")
        self.assertEqual(plan["measured_seconds"], "NOT_MEASURED")

    def test_requests_and_rate_and_duration_are_exclusive(self):
        with self.assertRaises(profiles.ConfigError):
            profiles.compile_plan("extended", scenarios=["read_one"], requests=10, rate=100)
        with self.assertRaises(profiles.ConfigError):
            profiles.compile_plan("extended", scenarios=["read_one"], requests=10, duration=5)

    def test_rate_model_refuses_unsupported_scenario(self):
        with self.assertRaisesRegex(profiles.ConfigError, "rate"):
            profiles.compile_plan("extended", scenarios=["sort"], rate=100)


class RateLimitsOfTheOpenLoopPath(unittest.TestCase):
    def test_plan_refuses_what_the_runner_would_refuse(self):
        for kwargs in ({"rate": 123}, {"rate": 100, "duration": 5},
                       {"rate": 100, "duration": 10, "dataset": 25000}):
            with self.assertRaisesRegex(profiles.ConfigError, "rate"):
                profiles.compile_plan("extended", scenarios=["read_one"], **kwargs)
        with self.assertRaisesRegex(profiles.ConfigError, "rate"):
            profiles.compile_plan("extended", scenarios=["mixed_80_20"], rate=100, duration=10)

    def test_rate_plan_reports_no_warmup(self):
        plan = profiles.compile_plan("extended", scenarios=["read_one"], rate=100, duration=10)
        self.assertEqual((plan["warmup_seconds"], plan["total_warmup_seconds"]), (0, 0))

    def test_supported_rate_plan(self):
        plan = profiles.compile_plan("extended", scenarios=["read_one"], rate=100, duration=10)
        self.assertEqual(plan["model"], "rate")

    def plan(self, rate, concurrency=None):
        return profiles.compile_plan("extended", scenarios=["read_one"], rate=rate, duration=10,
                                     concurrency=concurrency)

    def test_more_than_one_concurrency_is_refused(self):
        with self.assertRaisesRegex(profiles.ConfigError, "ignores concurrency"):
            self.plan(100, [10, 50])

    def test_concurrency_label_is_what_the_generator_preallocates(self):
        self.assertEqual(self.plan(100)["concurrency"], [10])
        self.assertEqual(self.plan(100, [10])["trials"][0]["concurrency"], 10)
        self.assertEqual(self.plan(1000)["trials"][0]["concurrency"], 100)
        with self.assertRaisesRegex(profiles.ConfigError, "does not control"):
            self.plan(100, [200])

    def test_preallocation_matches_the_k6_script(self):
        script = (profiles.ROOT / "workloads/point-read.js").read_text()
        self.assertIn("Math.min(1000,Math.max(10,Math.ceil(plan.rate/10)))", script)


class Realtime(unittest.TestCase):
    def test_plan_with_too_many_deliveries_is_refused(self):
        with self.assertRaisesRegex(profiles.ConfigError, "deliveries"):
            profiles.compile_plan("extended", scenarios=["realtime"], concurrency=[1000],
                                  duration=300)


class Command(unittest.TestCase):
    def test_plan_lists_required_information(self):
        code, out, _ = run_cli("plan", "--profile", "quick", "--format", "json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        for key in ("workloads", "source", "dataset", "trial_count", "measured_seconds",
                    "warmup_seconds", "estimated_setup", "resource_requirements", "output_files"):
            self.assertIn(key, plan)
        self.assertRegex(plan["source"]["revision"], r"^[0-9a-f]{40}$")

    def test_unknown_scenario_is_a_configuration_error(self):
        code, _, err = run_cli("plan", "--profile", "extended", "--scenario", "nope")
        self.assertEqual(code, 2)
        self.assertIn("unknown scenario", err)

    def test_bad_revision_is_rejected(self):
        code, _, err = run_cli("plan", "--profile", "quick", "--revision", "main; rm -rf /")
        self.assertEqual(code, 2)
        self.assertIn("revision", err)

    def test_only_single_host_ruxbase_is_accepted(self):
        for argv in (("--target", "supabase"), ("--topology", "distributed")):
            code, _, _ = run_cli("plan", "--profile", "quick", *argv)
            self.assertEqual(code, 2)


class CheckoutPlan(unittest.TestCase):
    """`plan` must show the commit that the run will use."""

    def revision(self, *argv):
        with mock.patch("singlehost.source.checkout_revision", return_value="d" * 40):
            return json.loads(run_cli("plan", "--format", "json", "--checkout", "/x", *argv)[1]
                              )["source"]["revision"]

    def test_checkout_without_revision_shows_its_head(self):
        self.assertEqual(self.revision(), "d" * 40)

    def test_explicit_revision_wins_even_when_it_is_the_locked_one(self):
        locked = profiles.compile_plan("quick")["source"]["locked_revision"]
        self.assertEqual(self.revision("--revision", locked), locked)


class ExitStatus(unittest.TestCase):
    def outcome(self, status, validation):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "manifest.json").write_text(json.dumps({"status": status}))
            Path(tmp, "validation.json").write_text(json.dumps({"status": validation}))
            with mock.patch("singlehost.runner.run", return_value=tmp):
                return run_cli("quick", "--output", tmp)[0]

    def test_complete_and_valid_is_success(self):
        self.assertEqual(self.outcome("COMPLETE", "PASS"), 0)

    def test_invalid_trials_are_not_success(self):
        self.assertEqual(self.outcome("COMPLETE", "FAIL"), 1)


class Compare(unittest.TestCase):
    def test_arms_alternate_and_cover_identical_cells(self):
        plan = profiles.compile_plan("quick", arms={"baseline": "a" * 40, "candidate": "b" * 40},
                                     repetitions=2)
        cells = {}
        for t in plan["trials"]:
            cells.setdefault(t["arm"], []).append((t["scenario"], t["concurrency"], t["repetition"]))
        self.assertEqual(sorted(cells["baseline"]), sorted(cells["candidate"]))
        self.assertEqual([t["arm"] for t in plan["trials"][:4]],
                         ["baseline", "candidate", "candidate", "baseline"])

    def test_each_cell_alternates_which_arm_goes_first(self):
        plan = profiles.compile_plan("standard", arms={"baseline": "a" * 40, "candidate": "b" * 40})
        first = {}
        for t in plan["trials"][::2]:
            first.setdefault((t["scenario"], t["concurrency"]), []).append(t["arm"])
        for cell, arms in first.items():
            self.assertNotEqual(arms[0], arms[1], cell)
            self.assertNotEqual(arms[1], arms[2], cell)

    def test_too_few_runs_are_announced(self):
        argv = ("compare", "--baseline", "a" * 40, "--candidate", "b" * 40, "--dry-run")
        code, _, err = run_cli(*argv, "--runs", "2")
        self.assertEqual((code, "INSUFFICIENT_DATA" in err), (0, True))
        self.assertEqual(run_cli(*argv, "--profile", "standard", "--runs", "3")[2], "")

    def test_revision_is_refused(self):
        code, _, err = run_cli("compare", "--baseline", "a" * 40, "--candidate", "b" * 40,
                               "--revision", "c" * 40, "--dry-run")
        self.assertEqual((code, "--revision" in err), (2, True))

    def test_compare_needs_both_revisions(self):
        code, _, _ = run_cli("compare", "--baseline", "a" * 40, "--dry-run")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
