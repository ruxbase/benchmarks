import unittest

import lan_confirmation as lcf


class ConfirmationPlanTest(unittest.TestCase):
    def setUp(self):
        self.plan = lcf.build_confirmation_plan()

    def test_ten_trials_of_query_at_250_for_ten_seconds(self):
        self.assertEqual(len(self.plan), 10)
        self.assertTrue(all(t["workload"] == "query" and t["rate"] == 250 and t["seconds"] == 10
                            for t in self.plan))

    def test_every_pair_has_both_revisions_once(self):
        for pair in range(1, 6):
            revisions = sorted(t["revision"] for t in self.plan if t["repetition"] == pair)
            self.assertEqual(revisions, ["baseline", "candidate"])

    def test_order_is_predeclared_alternating_three_to_two(self):
        baseline_first = [pair for pair in range(1, 6)
                          if next(t for t in self.plan if t["repetition"] == pair and t["position"] == 1)
                          ["revision"] == "baseline"]
        self.assertEqual(baseline_first, [1, 3, 5])

    def test_total_is_one_hundred_seconds_and_fits_the_remaining_ledger(self):
        self.assertEqual(lcf.validate_confirmation_budget(self.plan), 100)

    def test_a_plan_beyond_the_remaining_budget_is_refused(self):
        plan = [dict(t, seconds=20) for t in self.plan]
        with self.assertRaisesRegex(ValueError, "remaining measured budget"):
            lcf.validate_confirmation_budget(plan)


if __name__ == "__main__":
    unittest.main()
