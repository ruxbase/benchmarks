import unittest

import lan_clock as clk
import lan_generator as gen
import lan_report as rep


class ClockEstimateTest(unittest.TestCase):
    def test_lowest_round_trip_probe_gives_the_offset_and_half_rtt_uncertainty(self):
        probes = [(0, 500, 1000), (2000, 2330, 2010), (3000, 3340, 3030)]
        est = clk.best_probe(probes)
        self.assertEqual(est["rtt_ms"], 10)
        self.assertAlmostEqual(est["offset_ms"], 2330 - 2005, places=3)
        self.assertAlmostEqual(est["uncertainty_ms"], 5.0)

    def test_empty_probe_set_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no clock probes"):
            clk.best_probe([])


class GeneratorCpuTest(unittest.TestCase):
    def test_parses_minutes_seconds_and_hours_cpu_time(self):
        self.assertAlmostEqual(gen.cpu_seconds("0:12.50"), 12.5)
        self.assertAlmostEqual(gen.cpu_seconds("1:02:03.25"), 3723.25)

    def test_day_form_cpu_time_is_parsed_not_refused(self):
        self.assertAlmostEqual(gen.cpu_seconds("1-02:03:04"), 93784.0)

    def test_instantaneous_utilization_is_the_cpu_time_delta_over_wall_delta(self):
        # one logical core fully busy for 1 s -> 100 %
        self.assertAlmostEqual(gen.instant_utilization(10.0, 0.0, 11.0, 1.0), 100.0)
        # 0.25 core busy -> 25 %
        self.assertAlmostEqual(gen.instant_utilization(10.0, 0.0, 10.25, 1.0), 25.0)

    def test_non_increasing_wall_time_is_refused(self):
        with self.assertRaisesRegex(ValueError, "wall"):
            gen.instant_utilization(1.0, 5.0, 2.0, 5.0)


class WindowInterpolationTest(unittest.TestCase):
    def test_counter_delta_spans_exactly_the_window_by_interpolation(self):
        rows = [{"wall_ms": t, "v": t * 1000} for t in range(9000, 22000, 1000)]  # 1 Hz counter, 1 s grid
        delta = rep.counter_delta(rows, 9500, 19500, "v")
        self.assertAlmostEqual(delta, 10_000_000.0)  # 10 s of counter growth at 1e6 units/s

    def test_window_outside_the_samples_is_refused(self):
        rows = [{"wall_ms": t, "v": t} for t in range(0, 5000, 1000)]
        with self.assertRaisesRegex(ValueError, "outside"):
            rep.counter_delta(rows, 4500, 9000, "v")


if __name__ == "__main__":
    unittest.main()
