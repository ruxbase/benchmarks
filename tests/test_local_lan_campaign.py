"""TDD for the bounded LOCAL_BARE_METAL_LAN campaign matrix and duration accounting.

The matrix is the owner-approved subset: 18 measured slots, each with one
10-second warm-up at the same rate, about 360 seconds of scheduled load in total.
Unsupported or non-equivalent cells are reported, never counted as successes.
"""

import unittest

import local_lan_campaign as lc

PLATFORMS = ("ruxbase", "supabase", "appwrite", "trailbase")


def slots_for(platform):
    return [slot for slot in lc.MATRIX if slot["platform"] == platform and slot["status"] == "PLANNED"]


class MatrixTests(unittest.TestCase):
    def test_platform_order_is_the_approved_sequence(self):
        self.assertEqual(lc.PLATFORM_ORDER, PLATFORMS)

    def test_eighteen_measured_slots_in_total(self):
        planned = [slot for slot in lc.MATRIX if slot["status"] == "PLANNED"]
        self.assertEqual(len(planned), 18)

    def test_per_platform_slot_counts_match_the_approved_subset(self):
        counts = {p: len(slots_for(p)) for p in PLATFORMS}
        self.assertEqual(counts, {"ruxbase": 5, "supabase": 5, "appwrite": 3, "trailbase": 5})

    def test_appwrite_has_no_mixed_or_realtime_slot(self):
        modes = {slot["mode"] for slot in slots_for("appwrite")}
        self.assertEqual(modes, {"read", "query", "auth"})

    def test_appwrite_mixed_and_realtime_are_recorded_not_equivalent(self):
        cells = {(c["platform"], c["mode"]): c["status"] for c in lc.MATRIX if c["platform"] == "appwrite"}
        self.assertEqual(cells[("appwrite", "mixed")], "NOT_EQUIVALENT")
        self.assertEqual(cells[("appwrite", "realtime")], "NOT_EQUIVALENT")

    def test_storage_and_timed_crud_stay_not_run_on_every_platform(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                cells = {c["mode"]: c["status"] for c in lc.MATRIX if c["platform"] == platform}
                self.assertEqual(cells["storage"], "NOT_RUN")
                self.assertEqual(cells["timed_crud"], "NOT_RUN")

    def test_warm_up_and_trial_rates_follow_the_design(self):
        for slot in lc.MATRIX:
            if slot["status"] != "PLANNED":
                continue
            with self.subTest(slot=slot):
                expected_rate = 10 if slot["mode"] == "mixed" else 100
                self.assertEqual(slot["rate"], expected_rate)
                self.assertEqual(slot["seconds"], 10)
                self.assertEqual(slot["warm_up_seconds"], 10)


class DurationTests(unittest.TestCase):
    def test_scheduled_load_including_warm_ups_is_about_360_seconds(self):
        self.assertEqual(lc.scheduled_seconds(), 360)

    def test_scheduled_load_is_within_the_hard_maximum(self):
        self.assertLessEqual(lc.scheduled_seconds(), lc.HARD_MAX_SECONDS)
        self.assertEqual(lc.HARD_MAX_SECONDS, 1800)

    def test_platform_slice_sums_to_its_own_accounting(self):
        total = sum(lc.scheduled_seconds(platform=p) for p in PLATFORMS)
        self.assertEqual(total, lc.scheduled_seconds())


class HarnessPendingTests(unittest.TestCase):
    def test_harness_pending_slot_does_not_block_other_slots(self):
        def runner(slot):
            if slot["mode"] in ("auth", "realtime"):
                return "NOT_RUN_HARNESS_PENDING"
            return "DIAGNOSTIC_PASS"

        result = lc.execute(runner)
        ruxbase = {row["mode"]: row["status"] for row in result if row["platform"] == "ruxbase"}
        self.assertEqual(ruxbase["mixed"], "DIAGNOSTIC_PASS")
        self.assertEqual(ruxbase["auth"], "NOT_RUN_HARNESS_PENDING")
        self.assertEqual(ruxbase["realtime"], "NOT_RUN_HARNESS_PENDING")

    def test_planned_modes_run_before_harness_pending_ones(self):
        order = [row["mode"] for row in lc.MATRIX if row["platform"] == "ruxbase" and row["status"] == "PLANNED"]
        self.assertEqual(order, ["read", "query", "mixed", "auth", "realtime"])


class ExitCodeTests(unittest.TestCase):
    def test_zero_only_when_every_planned_slot_passed(self):
        passing = [{"status": "DIAGNOSTIC_PASS"}, {"status": "NOT_RUN"}, {"status": "NOT_EQUIVALENT"}]
        self.assertEqual(lc.exit_code_for(passing), 0)

    def test_any_planned_slot_not_passed_is_one(self):
        for status in ("FAIL", "INVALID_EVIDENCE", "BLOCKED", "BLOCKED_AFTER_FAILURE", "NOT_RUN_HARNESS_PENDING"):
            with self.subTest(status=status):
                self.assertEqual(lc.exit_code_for([{"status": "DIAGNOSTIC_PASS"}, {"status": status}]), 1)

    def test_no_planned_slots_is_refused_not_success(self):
        with self.assertRaises(ValueError):
            lc.exit_code_for([{"status": "NOT_RUN"}])


class CampaignLoopTests(unittest.TestCase):
    def test_invalid_trial_blocks_rest_of_its_platform_only(self):
        calls = []

        def runner(slot):
            calls.append((slot["platform"], slot["mode"]))
            failing = (slot["platform"], slot["mode"]) == ("ruxbase", "read")
            return "INVALID_EVIDENCE" if failing else "DIAGNOSTIC_PASS"

        result = lc.execute(runner)
        ruxbase = [row for row in result if row["platform"] == "ruxbase" and row["status"] != "NOT_RUN"]
        self.assertEqual(ruxbase[0]["status"], "INVALID_EVIDENCE")
        self.assertEqual({row["status"] for row in ruxbase[1:]}, {"BLOCKED_AFTER_FAILURE"})
        self.assertFalse(any(platform == "ruxbase" for platform, _ in calls[1:]))
        self.assertIn(("trailbase", "read"), calls)

    def test_unadmitted_platform_is_blocked_not_run(self):
        result = lc.execute(lambda slot: "DIAGNOSTIC_PASS", blocked_platforms={"supabase"})
        supabase = [s for s in result if s["platform"] == "supabase" and s["status"] != "NOT_RUN"]
        self.assertTrue(supabase)
        self.assertTrue(all(s["status"] == "BLOCKED" for s in supabase))


if __name__ == "__main__":
    unittest.main()
