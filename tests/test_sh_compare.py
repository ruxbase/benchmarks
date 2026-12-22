import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from singlehost import compare
from singlehost.stats import NOT_MEASURED

GIB = 1024 ** 3


def row(arm, repetition, throughput=1000, latency=1000, **extra):
    ops = throughput * 5
    return {"trial_id": f"t-{arm}-{extra.get('scenario', 'read_one')}-{repetition}", "scenario": "read_one",
            "model": "duration", "concurrency": 10, "elapsed_ns": 5_000_000_000, "attempted": ops,
            "completed": ops, "successful": ops, "valid_ops": ops, "http_errors": 0, "timeouts": 0,
            "transport_errors": 0, "semantic_failures": 0, "incorrect_bodies": 0, "unexpected_authz": 0,
            "dropped": 0, "latency": {"p50_us": latency, "p95_us": 2 * latency, "p99_us": 3 * latency},
            "repetition": repetition, "status": "VALID", "arm": arm, **extra}


def resource(measurement, cost=100, memory=GIB, saturated=False, throttled=0):
    service = {"memory_current_max": memory, "cpu_throttled_us": throttled}
    return {"trial_id": measurement["trial_id"], "cpu_us_per_valid_op": cost, "generator_saturated": saturated,
            "services": {"app": service, "postgres": service}}


def paired(baseline, candidate, **kwargs):
    rows = [row("baseline", i, value) for i, value in enumerate(baseline, 1)]
    return rows + [row("candidate", i, value, **kwargs) for i, value in enumerate(candidate, 1)]


def single(rows, resources=None, **kwargs):
    resources = [resource(r) for r in rows] if resources is None else resources
    result = compare.compare(rows, resources, **kwargs)
    return result["cells"][0]


class OrderTest(unittest.TestCase):
    TRIALS = [{"scenario": "read_one", "concurrency": 10}, {"scenario": "list", "concurrency": 10}]

    def test_order_alternates_arms_within_and_between_repetitions(self):
        order = compare.build_order(self.TRIALS, 3)
        first = [o["arm"][0] for o in order if o["trial"]["scenario"] == "read_one"]
        second = [o["arm"][0] for o in order if o["trial"]["scenario"] == "list"]
        self.assertEqual("".join(first), "bccbbc")
        self.assertEqual("".join(second), "cbbccb")
        self.assertEqual([o["order"] for o in order], list(range(1, 13)))

    def test_order_is_deterministic_and_does_not_alias_its_input(self):
        trials = copy.deepcopy(self.TRIALS)
        order = compare.build_order(trials, 2)
        self.assertEqual(order, compare.build_order(trials, 2))
        order[0]["trial"]["scenario"] = "changed"
        self.assertEqual(trials, self.TRIALS)

    def test_invalid_plans_are_refused(self):
        for trials, repetitions in (([], 3), (self.TRIALS, 0), (self.TRIALS, True)):
            with self.assertRaises(ValueError):
                compare.build_order(trials, repetitions)


class VerdictTest(unittest.TestCase):
    def test_consistent_drop_is_a_regression(self):
        cell = single(paired([1000, 1010, 990], [900, 909, 891]))
        self.assertEqual(cell["verdict"], "REGRESSION")
        self.assertEqual(cell["metrics"]["throughput"]["paired_differences_pct"], [-10.0, -10.0, -10.0])
        self.assertEqual(cell["metrics"]["throughput"]["change_absolute"], -100)
        self.assertEqual(cell["metrics"]["throughput"]["baseline"]["min"], 990)

    def test_consistent_gain_is_an_improvement(self):
        self.assertEqual(single(paired([1000] * 3, [1100] * 3))["verdict"], "IMPROVEMENT")

    def test_latency_regression_is_not_hidden_by_equal_throughput(self):
        cell = single(paired([1000] * 3, [1000] * 3, latency=1300))
        self.assertEqual(cell["verdict"], "REGRESSION")
        self.assertEqual(cell["metrics"]["throughput"]["verdict"], "NO_CHANGE")

    def test_small_consistent_difference_is_no_change(self):
        self.assertEqual(single(paired([1000] * 3, [1010] * 3))["verdict"], "NO_CHANGE")
        self.assertEqual(single(paired([1000] * 3, [1000] * 3))["verdict"], "NO_CHANGE")

    def test_noise_inside_the_threshold_is_no_change(self):
        cell = single(paired([1000] * 3, [1010, 990, 1005]))
        self.assertEqual(cell["verdict"], "NO_CHANGE")
        self.assertTrue(cell["metrics"]["throughput"]["within_threshold"])

    def test_mixed_signs_beyond_the_threshold_are_unstable(self):
        self.assertEqual(single(paired([1000] * 3, [1200, 800, 1005]))["verdict"], "UNSTABLE")

    def test_spread_above_the_threshold_is_unstable(self):
        self.assertEqual(single(paired([1000] * 3, [1500, 1200, 1300]))["verdict"], "UNSTABLE")

    def test_fewer_than_three_pairs_is_never_a_verdict(self):
        cell = single(paired([1000] * 2, [500] * 2))
        self.assertEqual(cell["verdict"], "INSUFFICIENT_DATA")
        self.assertIn("fewer than 3 valid pairs", cell["confounders"])

    def test_repetitions_are_paired_by_number_not_position(self):
        rows = paired([1000] * 3, [1100] * 3)
        rows[-1]["repetition"] = 4
        self.assertEqual(single(rows)["valid_pairs"], 2)

    def test_missing_arm_is_insufficient(self):
        cell = single(paired([1000] * 3, []))
        self.assertEqual(cell["verdict"], "INSUFFICIENT_DATA")
        self.assertIn("missing candidate trials", cell["confounders"])

    def test_incorrect_results_invalidate_the_cell(self):
        for field in ("incorrect_bodies", "semantic_failures", "unexpected_authz"):
            rows = paired([1000] * 3, [2000] * 3)
            rows[-1][field] = 1
            cell = single(rows)
            self.assertEqual(cell["verdict"], "INVALID")
            self.assertFalse(cell["correct"])

    def test_failed_trial_is_not_dropped_to_reach_a_verdict(self):
        rows = paired([1000] * 4, [1100] * 4)
        rows[-1]["status"] = "FAILED"
        self.assertEqual(single(rows)["verdict"], "INVALID")

    def test_saturated_generator_invalidates_the_cell(self):
        rows = paired([1000] * 3, [1100] * 3)
        cell = single(rows, [resource(r, saturated=True) for r in rows])
        self.assertEqual(cell["verdict"], "INVALID")
        self.assertIn("load generator saturated", cell["confounders"])

    def test_unknown_saturation_and_throttling_are_reported(self):
        rows = paired([1000] * 3, [1100] * 3)
        cell = single(rows, [resource(r, saturated=NOT_MEASURED, throttled=5) for r in rows])
        self.assertEqual(cell["verdict"], "IMPROVEMENT")
        self.assertIn("load generator saturation not measured", cell["confounders"])
        self.assertIn("app CPU throttled", cell["confounders"])

    def test_offered_bound_throughput_is_labelled(self):
        rows = [{**r, "throughput_kind": "offered_bound"} for r in paired([1000] * 3, [1000] * 3)]
        cell = single(rows)
        self.assertEqual(cell["throughput_kind"], "offered_bound")
        self.assertIn("throughput bounded by the offered rate", cell["confounders"])
        self.assertEqual(single(paired([1000] * 3, [1000] * 3))["throughput_kind"], "closed_loop")

    def test_cell_carries_its_smallest_latency_sample_count(self):
        rows = paired([1000] * 3, [1000] * 3)
        self.assertEqual(single(rows)["latency_samples"], NOT_MEASURED)
        counted = [{**r, "latency": {**r["latency"], "count": 100 + i}} for i, r in enumerate(rows)]
        self.assertEqual(single(counted)["latency_samples"], 100)

    def test_mismatched_identity_invalidates_the_cell(self):
        rows = paired([1000] * 3, [1100] * 3, dataset="other")
        for r in rows[:3]:
            r["dataset"] = "first"
        cell = single(rows)
        self.assertEqual(cell["verdict"], "INVALID")
        self.assertIn("mismatched dataset", cell["confounders"])
        environments = {"baseline": {"cpus": 4}, "candidate": {"cpus": 8}}
        self.assertEqual(single(paired([1000] * 3, [1100] * 3), environments=environments)["verdict"], "INVALID")

    def test_duplicate_trials_invalidate_the_cell(self):
        rows = paired([1000] * 3, [1100] * 3)
        rows.append(dict(rows[0], trial_id="again"))
        self.assertEqual(single(rows)["verdict"], "INVALID")

    def test_resources_keep_absolute_and_relative_change_apart(self):
        rows = paired([1000] * 3, [1000] * 3)
        resources = [resource(r, cost=100 if r["arm"] == "baseline" else 120,
                              memory=GIB if r["arm"] == "baseline" else GIB // 2) for r in rows]
        metrics = single(rows, resources)["resources"]
        self.assertEqual(metrics["cpu_us_per_valid_op"]["change_absolute"], 20)
        self.assertEqual(metrics["cpu_us_per_valid_op"]["change_pct"], 20.0)
        self.assertEqual(metrics["app_memory_bytes"]["change_absolute"], -GIB // 2)
        self.assertEqual(metrics["app_memory_bytes"]["change_pct"], -50.0)

    def test_unmeasured_resources_stay_unmeasured(self):
        metrics = single(paired([1000] * 3, [1000] * 3), [])["resources"]
        self.assertEqual(metrics["cpu_us_per_valid_op"]["change_absolute"], NOT_MEASURED)

    def test_result_disclaims_statistical_proof(self):
        rows = paired([1000] * 3, [1000] * 3)
        result = compare.compare(rows, [])
        self.assertIn("not statistical proof", result["statement"])
        self.assertEqual(result["thresholds"], {"throughput_pct": 5, "latency_pct": 10})

    def test_rows_without_an_arm_are_refused(self):
        with self.assertRaises(ValueError):
            compare.compare([{**row("baseline", 1), "arm": "other"}], [])


if __name__ == "__main__":
    unittest.main()
