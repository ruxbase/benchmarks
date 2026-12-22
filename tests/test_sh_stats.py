import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from singlehost import stats
from singlehost.stats import NOT_MEASURED

VECTORS = json.loads((ROOT / "tests" / "sh_data" / "loghist_v1_vectors.json").read_text())


def histogram(values):
    counts = {}
    for value in values:
        index = stats.loghist_index(value)
        counts[index] = counts.get(index, 0) + 1
    return {"scheme": "loghist-v1", "sub_bits": 6, "buckets": sorted([i, c] for i, c in counts.items())}


class HistogramTest(unittest.TestCase):
    def test_shared_vectors(self):
        for row in VECTORS["buckets"]:
            with self.subTest(row=row):
                self.assertEqual(stats.loghist_index(row["value_us"]), row["index"])
                self.assertEqual(stats.loghist_upper(row["index"]), row["upper_us"])

    def test_every_value_is_inside_its_bucket_within_the_error_bound(self):
        previous = -1
        for value in list(range(5000)) + [10**5, 10**6, 10**7 + 3]:
            index = stats.loghist_index(value)
            self.assertGreaterEqual(index, previous)
            previous = index
            upper = stats.loghist_upper(index)
            self.assertGreaterEqual(upper, value)
            self.assertLessEqual(upper - value, value / 64)

    def test_percentile_is_the_bucket_upper_bound(self):
        for case in VECTORS["percentiles"]:
            merged = stats.merge_histograms([histogram(case["values_us"])])
            for quantile, expected in case["expected"].items():
                with self.subTest(case=case["name"], quantile=quantile):
                    self.assertEqual(stats.histogram_percentile(merged, float(quantile)), expected)

    def test_pooling_merges_histograms_instead_of_averaging_percentiles(self):
        fast, slow = histogram([10] * 99), histogram([1000])
        pooled = stats.merge_histograms([fast, slow])
        self.assertEqual(stats.histogram_percentile(pooled, 0.5), 10)
        self.assertEqual(stats.histogram_percentile(pooled, 0.999), 1007)
        self.assertEqual(sum(count for _, count in pooled["buckets"]), 100)

    def test_unknown_schemes_and_malformed_buckets_are_refused(self):
        for bad in ({"scheme": "hdr", "sub_bits": 6, "buckets": []},
                    {"scheme": "loghist-v1", "sub_bits": 5, "buckets": []},
                    {"scheme": "loghist-v1", "sub_bits": 6, "buckets": [[1, -1]]},
                    {"scheme": "loghist-v1", "sub_bits": 6, "buckets": [[1, 1], [1, 1]]}, None):
            with self.assertRaises(ValueError):
                stats.merge_histograms([bad])

    def test_empty_histogram_has_no_percentile(self):
        self.assertIsNone(stats.histogram_percentile(stats.merge_histograms([]), 0.5))


class SummaryTest(unittest.TestCase):
    def test_median_range_and_spread(self):
        self.assertEqual(stats.summarize([12, 10, 11]),
                         {"n": 3, "missing": 0, "median": 11, "min": 10, "max": 12, "spread_pct": 18.182})

    def test_missing_values_are_counted_and_never_become_zero(self):
        self.assertEqual(stats.summarize([5, NOT_MEASURED, None])["missing"], 2)
        self.assertEqual(stats.summarize([5, NOT_MEASURED, None])["median"], 5)
        self.assertEqual(stats.summarize([NOT_MEASURED, None]), NOT_MEASURED)

    def test_zero_median_has_no_relative_spread(self):
        self.assertEqual(stats.summarize([0, 0])["spread_pct"], NOT_MEASURED)

    def test_booleans_and_non_finite_numbers_are_not_measurements(self):
        for value in (True, float("nan"), float("inf"), "3", None):
            self.assertFalse(stats.is_number(value))


if __name__ == "__main__":
    unittest.main()
