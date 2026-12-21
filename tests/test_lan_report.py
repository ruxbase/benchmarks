import unittest

import lan_report as rep

WINDOW = {"start_unix_ms": 10_000, "end_unix_ms": 20_000, "kind": "k6_nominal_arrival_window"}
APP = "aaaaaaaaaaaa"
PG = "bbbbbbbbbbbb"


def row(wall, container, cpu, rios=0, wios=0, mem=1000):
    return {"wall_ms": wall, "container": container, "cpu_usage_usec": cpu, "memory_current": mem,
            "memory_peak": mem, "io_rbytes": 0, "io_wbytes": 0, "io_rios": rios, "io_wios": wios,
            "pids": 5}


class WindowMetricsTest(unittest.TestCase):
    def samples(self):
        rows = []
        for wall in (9_000, 10_000, 15_000, 20_000, 21_000):
            elapsed = (wall - 9_000) / 1000
            rows.append(row(wall, APP, cpu=int(2_000_000 * elapsed), rios=int(10 * elapsed), mem=500 + wall % 7))
            rows.append(row(wall, PG, cpu=int(1_000_000 * elapsed), rios=int(4 * elapsed), wios=int(6 * elapsed),
                            mem=900))
        return rows

    def test_cpu_uses_the_counters_inside_the_measured_window(self):
        metrics = rep.window_metrics(self.samples(), WINDOW, APP, PG, valid_requests=1000)
        # app: 10 s at 2 CPU-seconds per second (counters at 10_000 and 20_000 ms)
        self.assertAlmostEqual(metrics["app_cpu_cores"], 2.0)
        self.assertAlmostEqual(metrics["postgres_cpu_cores"], 1.0)
        self.assertAlmostEqual(metrics["cpu_seconds_per_success"], 0.03)

    def test_iops_count_read_and_write_operations_over_the_window(self):
        metrics = rep.window_metrics(self.samples(), WINDOW, APP, PG, valid_requests=1000)
        self.assertAlmostEqual(metrics["postgres_iops"], 10.0)

    def test_refuses_a_window_without_samples(self):
        with self.assertRaisesRegex(ValueError, "no samples"):
            rep.window_metrics([], WINDOW, APP, PG, valid_requests=1)


class AggregateTest(unittest.TestCase):
    def test_median_range_and_percent_change_per_cell(self):
        values = {"baseline": [100.0, 110.0, 90.0], "candidate": [120.0, 132.0, 108.0]}
        cell = rep.compare(values)
        self.assertEqual(cell["baseline"]["median"], 100.0)
        self.assertEqual(cell["baseline"]["range"], [90.0, 110.0])
        self.assertAlmostEqual(cell["change_percent"], 20.0)

    def test_refuses_an_incomplete_cell(self):
        with self.assertRaisesRegex(ValueError, "three repetitions"):
            rep.compare({"baseline": [1.0], "candidate": [2.0, 3.0, 4.0]})


if __name__ == "__main__":
    unittest.main()
