import unittest

import confirmation_analysis as ca


class ClassifyTest(unittest.TestCase):
    def test_all_five_pairs_faster_by_more_than_ten_percent_is_supported_within_scope(self):
        result = ca.classify([10, 10, 10, 10, 10], [8, 8.1, 7.9, 8, 8.2])
        self.assertEqual(result["label"], "SUPPORTED_WITHIN_TESTED_SCOPE")
        self.assertEqual(result["favourable_pairs"], 5)

    def test_five_of_five_is_not_stronger_than_the_sign_test_floor(self):
        result = ca.classify([10] * 5, [8] * 5)
        self.assertAlmostEqual(result["sign_test_p_two_sided"], 0.0625)

    def test_slower_candidate_is_a_regression_requiring_investigation(self):
        result = ca.classify([10, 10, 10, 10, 10], [12, 12.1, 11.9, 12, 12.2])
        self.assertEqual(result["label"], "REGRESSION_REQUIRING_INVESTIGATION")

    def test_overlapping_small_change_is_no_measurable_change(self):
        result = ca.classify([10, 11, 9, 10, 10], [10.1, 10.9, 9.2, 10, 9.9])
        self.assertEqual(result["label"], "NO_MEASURABLE_CHANGE")

    def test_zero_baseline_is_refused(self):
        with self.assertRaisesRegex(ValueError, "zero"):
            ca.classify([0, 0], [1, 1])

    def test_unequal_pairs_are_refused(self):
        with self.assertRaisesRegex(ValueError, "equal-length"):
            ca.classify([1, 2], [1])


if __name__ == "__main__":
    unittest.main()
