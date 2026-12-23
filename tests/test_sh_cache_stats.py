"""Cache hit rate and the seeding time that cached data avoided."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from singlehost import cache_stats

SEEDED = {"cost_seconds": {"seed": 700.0}}
PREPARED = {"cost_seconds": {"seed": 700.0, "prepare": 40.0}}


class Saved(unittest.TestCase):
    def test_a_prepared_hit_avoids_seeding_and_preparation(self):
        self.assertEqual(cache_stats.saved(PREPARED, prepared=True), 740.0)

    def test_a_base_hit_still_prepares_its_scenarios(self):
        self.assertEqual(cache_stats.saved(SEEDED, prepared=False), 700.0)

    def test_an_unrecorded_cost_is_unknown_not_zero(self):
        self.assertIsNone(cache_stats.saved({}, prepared=False))
        self.assertIsNone(cache_stats.saved({"cost_seconds": {"prepare": 1.0}}, prepared=True))


class Summary(unittest.TestCase):
    def test_hit_rate_and_total(self):
        found = cache_stats.summarize([{"cache": "hit", "time_saved_seconds": 700.0},
                                       {"cache": "miss", "time_saved_seconds": 0.0}])
        self.assertEqual(found, {"lookups": 2, "hits": 1, "hit_rate": 0.5,
                                 "time_saved_seconds": 700.0, "hits_of_unknown_cost": 0})

    def test_hits_of_unknown_cost_are_counted_apart(self):
        found = cache_stats.summarize([{"cache": "hit", "time_saved_seconds": None}])
        self.assertEqual((found["time_saved_seconds"], found["hits_of_unknown_cost"]), (0.0, 1))


class Ledger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_runs_accumulate(self):
        hit = cache_stats.summarize([{"cache": "hit", "time_saved_seconds": 10.0}])
        miss = cache_stats.summarize([{"cache": "miss", "time_saved_seconds": 0.0}])
        cache_stats.record(self.home, miss)
        cache_stats.record(self.home, hit)
        self.assertEqual(cache_stats.totals(self.home),
                         {"lookups": 2, "hits": 1, "hit_rate": 0.5,
                          "time_saved_seconds": 10.0, "hits_of_unknown_cost": 0})

    def test_no_history_has_no_hit_rate(self):
        self.assertIsNone(cache_stats.totals(self.home)["hit_rate"])

    def test_a_damaged_ledger_starts_again(self):
        (self.home / cache_stats.LEDGER).write_text("{")
        self.assertEqual(cache_stats.totals(self.home)["lookups"], 0)


class Robustness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.hit = cache_stats.summarize([{"cache": "hit", "time_saved_seconds": 10.0}])

    def test_wrong_value_types_count_as_damaged(self):
        for bad in ('"x"', "null", "true", "-1"):
            (self.home / cache_stats.LEDGER).write_text(
                f'{{"lookups": {bad}, "hits": 0, "time_saved_seconds": 0, "hits_of_unknown_cost": 0}}')
            with patch.object(cache_stats.progress, "note") as note:
                self.assertEqual(cache_stats.totals(self.home)["lookups"], 0)
                cache_stats.record(self.home, self.hit)
            self.assertIn("damaged", note.call_args_list[0].args[0])

    def test_a_ledger_that_cannot_be_written_only_warns(self):
        with patch.object(cache_stats, "write_private_json", side_effect=OSError("full")), \
                patch.object(cache_stats.progress, "note") as note:
            cache_stats.record(self.home, self.hit)
        self.assertIn("not updated", note.call_args.args[0])

    def test_time_avoided_reads_as_unknown_when_no_hit_has_a_cost(self):
        unknown = cache_stats.summarize([{"cache": "hit", "time_saved_seconds": None}])
        self.assertIn("unknown", cache_stats.describe(unknown))
        self.assertNotIn("0 s", cache_stats.describe(unknown))
        self.assertIn("about 10 s", cache_stats.describe(self.hit))


if __name__ == "__main__":
    unittest.main()
