import unittest

import lan_campaign as lc


class PlanTest(unittest.TestCase):
    def test_plan_has_54_trials_covering_both_revisions_per_block(self):
        plan = lc.trial_plan()
        self.assertEqual(len(plan), 54)
        blocks = {}
        for t in plan:
            blocks.setdefault((t["workload"], t["rate"], t["repetition"]), []).append(t["revision"])
        self.assertEqual(len(blocks), 27)
        for revisions in blocks.values():
            self.assertEqual(sorted(revisions), ["baseline", "candidate"])

    def test_plan_uses_only_the_owner_workloads_and_rates(self):
        plan = lc.trial_plan()
        self.assertEqual({t["workload"] for t in plan}, {"read", "query", "mixed"})
        self.assertEqual({t["rate"] for t in plan}, {100, 250, 500})
        self.assertEqual({t["repetition"] for t in plan}, {1, 2, 3})

    def test_order_alternates_between_repetitions(self):
        for workload in ("read", "query", "mixed"):
            for rate in (100, 250, 500):
                first = {t["repetition"]: t["revision"] for t in lc.trial_plan()
                         if t["workload"] == workload and t["rate"] == rate and t["position"] == 1}
                self.assertEqual(first[1], "baseline")
                self.assertEqual(first[2], "candidate")
                self.assertEqual(first[3], "baseline")

    def test_measured_budget_is_within_the_separate_600_second_budget(self):
        plan = lc.trial_plan()
        self.assertEqual(sum(t["seconds"] for t in plan), 540)
        lc.validate_budget(plan)

    def test_budget_refuses_a_plan_over_600_seconds(self):
        plan = lc.trial_plan()
        plan.append(dict(plan[0], position=3, seconds=61))
        with self.assertRaisesRegex(ValueError, "600"):
            lc.validate_budget(plan)


class ExecutablePlanTest(unittest.TestCase):
    def test_executable_plan_has_42_trials_and_mixed_only_at_the_cap(self):
        plan = lc.executable_plan()
        self.assertEqual(len(plan), 42)
        mixed_rates = {t["rate"] for t in plan if t["workload"] == "mixed"}
        self.assertEqual(mixed_rates, {10})
        self.assertEqual({t["rate"] for t in plan if t["workload"] != "mixed"}, {100, 250, 500})

    def test_executable_plan_fits_the_600_second_budget_and_alternates_order(self):
        plan = lc.executable_plan()
        self.assertEqual(sum(t["seconds"] for t in plan), 420)
        lc.validate_budget(plan)
        first = {t["repetition"]: t["revision"] for t in plan if t["position"] == 1 and t["workload"] == "read" and t["rate"] == 100}
        self.assertEqual(first, {1: "baseline", 2: "candidate", 3: "baseline"})


class MetricTest(unittest.TestCase):
    def test_parses_cgroup_cpu_and_io_counters(self):
        cpu = lc.parse_cpu_stat("usage_usec 1234567\nuser_usec 1000000\nsystem_usec 234567\n")
        self.assertEqual(cpu, {"usage_usec": 1234567, "user_usec": 1000000, "system_usec": 234567})
        io = lc.parse_io_stat("8:0 rbytes=100 wbytes=200 rios=3 wios=4\n8:16 rbytes=50 wbytes=25 rios=1 wios=2\n")
        self.assertEqual(io, {"rbytes": 150, "wbytes": 225, "rios": 4, "wios": 6})

    def test_cpu_time_per_successful_request(self):
        self.assertAlmostEqual(lc.cpu_seconds_per_success(cpu_usec=2_000_000, successes=1000), 0.002)

    def test_cpu_time_per_success_refuses_zero_successes(self):
        with self.assertRaisesRegex(ValueError, "successful"):
            lc.cpu_seconds_per_success(cpu_usec=1, successes=0)


if __name__ == "__main__":
    unittest.main()
