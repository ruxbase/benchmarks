import unittest

import lan_ex02 as ex

WINDOW = {"start_unix_ms": 100_000, "end_unix_ms": 110_000}
MANIFEST = "52ba3d3abb89e998"
DIGESTS = {"posts": "aa", "comments": "bb"}


def scan(observed_ms, digests=DIGESTS, trial="trial-07", project="rbbench-000000000001"):
    return ex.build_receipt(phase="pre" if observed_ms < WINDOW["start_unix_ms"] else "post",
                            trial_id=trial, project=project, manifest_sha256=MANIFEST,
                            tables={t: {"rows": 1, "sha256": d} for t, d in digests.items()},
                            observed_unix_ms=observed_ms)


class PairValidationTest(unittest.TestCase):
    def test_pre_before_and_post_after_the_window_with_identical_digests_pass(self):
        pre, post = scan(95_000), scan(115_000)
        ex.validate_pair(pre, post, WINDOW, expected_post=DIGESTS)

    def test_pre_scan_taken_inside_the_window_is_rejected(self):
        pre, post = scan(105_000), scan(115_000)
        with self.assertRaisesRegex(ex.Ex02Error, "not pre-trial"):
            ex.validate_pair(pre, post, WINDOW, expected_post=DIGESTS)

    def test_post_scan_taken_before_the_window_is_rejected(self):
        pre, post = scan(95_000), scan(99_000)
        with self.assertRaisesRegex(ex.Ex02Error, "pre-generated"):
            ex.validate_pair(pre, post, WINDOW, expected_post=DIGESTS)

    def test_scans_from_another_trial_or_deployment_are_rejected(self):
        pre = scan(95_000)
        with self.assertRaisesRegex(ex.Ex02Error, "trial"):
            ex.validate_pair(pre, scan(115_000, trial="trial-08"), WINDOW, expected_post=DIGESTS)
        with self.assertRaisesRegex(ex.Ex02Error, "deployment"):
            ex.validate_pair(pre, scan(115_000, project="rbbench-000000000002"), WINDOW, expected_post=DIGESTS)

    def test_a_missing_post_scan_is_rejected_not_assumed(self):
        with self.assertRaisesRegex(ex.Ex02Error, "post-trial"):
            ex.validate_pair(scan(95_000), None, WINDOW, expected_post=DIGESTS)

    def test_post_digest_that_differs_from_the_expected_state_is_rejected(self):
        pre, post = scan(95_000), scan(115_000, digests={"posts": "aa", "comments": "ff"})
        with self.assertRaisesRegex(ex.Ex02Error, "comments"):
            ex.validate_pair(pre, post, WINDOW, expected_post=DIGESTS)

    def test_a_mixed_trial_expects_its_own_post_state(self):
        mutated = {"posts": "cc", "comments": "bb"}
        pre, post = scan(95_000), scan(115_000, digests=mutated)
        ex.validate_pair(pre, post, WINDOW, expected_post=mutated)

    def test_a_scan_with_a_different_manifest_is_rejected(self):
        pre = scan(95_000)
        post = dict(scan(115_000), manifest_sha256="0000")
        with self.assertRaisesRegex(ex.Ex02Error, "manifest"):
            ex.validate_pair(pre, post, WINDOW, expected_post=DIGESTS)


class ScanBindingTest(unittest.TestCase):
    def raw(self, observed, **over):
        base = {"observed_unix_ms": observed, "manifest_sha256": MANIFEST, "project": "rbbench-000000000001",
                "container": "c0ffee000001", "image_revision": "8039d91a541a6ab12f137faba121420e360b11b1",
                "tables": {t: {"rows": 1, "sha256": d} for t, d in DIGESTS.items()}}
        base.update(over)
        return base

    def test_receipt_binds_trial_deployment_container_and_image(self):
        r = ex.receipt_from_scan(self.raw(95_000), trial_id="trial-07", phase="pre")
        self.assertEqual((r["trial_id"], r["project"], r["container"], r["image_revision"]),
                         ("trial-07", "rbbench-000000000001", "c0ffee000001",
                          "8039d91a541a6ab12f137faba121420e360b11b1"))

    def test_scan_missing_a_binding_field_is_refused(self):
        raw = self.raw(95_000)
        del raw["container"]
        with self.assertRaisesRegex(ex.Ex02Error, "container"):
            ex.receipt_from_scan(raw, trial_id="trial-07", phase="pre")

    def test_container_or_image_change_between_pre_and_post_is_rejected(self):
        pre = ex.receipt_from_scan(self.raw(95_000), trial_id="trial-07", phase="pre")
        post = ex.receipt_from_scan(self.raw(115_000, container="c0ffee000002"), trial_id="trial-07", phase="post")
        with self.assertRaisesRegex(ex.Ex02Error, "runtime generation"):
            ex.validate_pair(pre, post, WINDOW, expected_post=DIGESTS)


class EvaluateTrialTest(unittest.TestCase):
    def raw(self, observed):
        return {"observed_unix_ms": observed, "manifest_sha256": MANIFEST, "project": "rbbench-000000000001",
                "container": "c0ffee000001", "image_revision": "8039d91a541a6ab12f137faba121420e360b11b1",
                "tables": {t: {"rows": 1, "sha256": d} for t, d in DIGESTS.items()}}

    def test_pre_and_matching_post_scans_pass(self):
        verdict = ex.evaluate_trial(self.raw(95_000), self.raw(115_000), "trial-07", WINDOW, DIGESTS)
        self.assertEqual(verdict["status"], "EX02_PASS")

    def test_missing_post_scan_is_recorded_not_passed(self):
        verdict = ex.evaluate_trial(self.raw(95_000), None, "trial-07", WINDOW, DIGESTS)
        self.assertEqual(verdict["status"], "EX02_FAIL")
        self.assertIn("post-trial scan is missing", verdict["reason"])

    def test_pre_scan_with_wrong_digest_fails(self):
        pre = self.raw(95_000)
        pre["tables"]["posts"] = {"rows": 1, "sha256": "bad"}
        verdict = ex.evaluate_trial(pre, self.raw(115_000), "trial-07", WINDOW, DIGESTS)
        self.assertEqual(verdict["status"], "EX02_FAIL")
        self.assertIn("pre-trial digest mismatch", verdict["reason"])

    def test_pre_scan_inside_window_fails(self):
        verdict = ex.evaluate_trial(self.raw(105_000), self.raw(115_000), "trial-07", WINDOW, DIGESTS)
        self.assertEqual(verdict["status"], "EX02_FAIL")


class HistoricalStatusTest(unittest.TestCase):
    def test_a_restore_status_without_digests_is_not_a_pre_receipt(self):
        status = ex.historical_status({"status": "RESTORED_AND_SCAN_MATCHED"})
        self.assertEqual(status, "PRE_STATUS_ONLY_NO_DIGESTS")

    def test_a_trial_without_any_post_scan_is_post_missing(self):
        self.assertEqual(ex.historical_status({"status": "RESTORED_AND_SCAN_MATCHED"}, post=None), "PRE_STATUS_ONLY_NO_DIGESTS")

    def test_a_failed_restore_is_failed(self):
        self.assertEqual(ex.historical_status({"status": "FAILED"}), "FAILED")


if __name__ == "__main__":
    unittest.main()
