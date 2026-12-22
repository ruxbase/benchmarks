import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from singlehost import sampler
from singlehost.stats import NOT_MEASURED

APP = "a" * 64
POSTGRES = "b" * 64
LOADGEN = "c" * 64
IDS = {"app": APP, "postgres": POSTGRES, "loadgen": LOADGEN}
WALL_OFFSET = 1_700_000_000.0


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.wall_step = 0.0

    def monotonic(self):
        return self.now

    def wall(self):
        return WALL_OFFSET + self.now + self.wall_step


def unix_ms(mono):
    return round((WALL_OFFSET + mono) * 1000)


class SamplerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.proc = root / "proc"
        self.cgroup = root / "cgroup"
        self.proc.mkdir()
        self.dirs = {
            "app": self.cgroup / "system.slice" / f"docker-{APP}.scope",
            "postgres": self.cgroup / "docker" / POSTGRES,
            "loadgen": self.cgroup / "user.slice" / "nested" / f"docker-{LOADGEN}.scope",
        }
        self.clock = FakeClock()
        self.pg = {"wal_position": 1000, "checkpoints": 3, "database_bytes": 5000,
                   "active_connections": 4, "replication_lag_bytes": None}
        for service in self.dirs:
            self.write(service, cpu=0)
        self.write_steal(0)

    def write(self, service, cpu, throttled=0, memory=1000, peak=9000, read=0, written=0):
        path = self.dirs[service]
        path.mkdir(parents=True, exist_ok=True)
        (path / "cpu.stat").write_text(f"usage_usec {cpu}\nuser_usec 1\nthrottled_usec {throttled}\n")
        (path / "memory.current").write_text(f"{memory}\n")
        (path / "memory.peak").write_text(f"{peak}\n")
        (path / "memory.stat").write_text(f"anon {memory // 2}\nfile {memory // 4}\n")
        (path / "io.stat").write_text(f"8:0 rbytes={read} wbytes={written} rios=1 wios=1 dbytes=0 dios=0\n")

    def write_steal(self, ticks):
        (self.proc / "stat").write_text(f"cpu  1 2 3 4 5 6 7 {ticks} 0 0\ncpu0 1 2 3 4 5 6 7 0 0 0\n")

    def make(self, **options):
        return sampler.Sampler(options.pop("ids", IDS), options.pop("pg", lambda sql: json.dumps(self.pg)),
                               proc_root=self.proc, cgroup_root=self.cgroup, clock=self.clock.monotonic,
                               wall_clock=self.clock.wall, clock_ticks=100, **options)

    def run_linear(self, target, seconds=10, rates=None, **write):
        """One sample per second; every service burns `rate` CPU microseconds per second."""
        rates = rates or {"app": 1_000_000, "postgres": 500_000, "loadgen": 200_000}
        for step in range(seconds + 1):
            for service, rate in rates.items():
                self.write(service, cpu=rate * step, read=4096 * step, written=8192 * step,
                           memory=1000 + step, **write)
            self.write_steal(step * 10)
            self.pg.update(wal_position=1000 + 700 * step, active_connections=step)
            target.sample()
            self.clock.now += 1.0

    def test_counters_are_interpolated_to_exactly_the_measured_window(self):
        target = self.make()
        self.run_linear(target)
        row = target.record("t1", unix_ms(102.5), unix_ms(107.5), 1000)
        self.assertEqual(row["services"]["app"]["cpu_us"], 5_000_000)
        self.assertEqual(row["services"]["postgres"]["cpu_us"], 2_500_000)
        self.assertEqual(row["services"]["app"]["io_read_bytes"], 20480)
        self.assertEqual(row["services"]["app"]["io_write_bytes"], 40960)
        self.assertEqual(row["cpu_us_per_valid_op"], 7500)
        self.assertEqual(row["postgres"]["wal_bytes"], 3500)
        self.assertEqual(row["postgres"]["checkpoints"], 0)
        self.assertEqual(row["host"]["steal_us"], 500_000)
        self.assertEqual(row["window"], {"start_unix_ms": unix_ms(102.5), "end_unix_ms": unix_ms(107.5)})

    def test_gauges_use_only_samples_inside_the_window(self):
        target = self.make()
        self.run_linear(target)
        row = target.record("t1", unix_ms(102.5), unix_ms(107.5), 1000)
        self.assertEqual(row["samples"], 5)
        self.assertEqual(row["services"]["app"]["memory_current_max"], 1007)
        self.assertEqual(row["services"]["app"]["memory_peak"], 9000)
        self.assertEqual(row["services"]["app"]["anon_max"], 503)
        self.assertEqual(row["postgres"]["active_connections_max"], 7)

    def test_absent_replication_is_not_measured_rather_than_zero(self):
        target = self.make()
        self.run_linear(target)
        row = target.record("t1", unix_ms(102), unix_ms(107), 10)
        self.assertEqual(row["postgres"]["replication_lag_bytes_max"], NOT_MEASURED)

    def test_invisible_cgroups_and_failing_postgres_are_not_measured(self):
        def broken(sql):
            raise OSError("no database")
        target = sampler.Sampler(IDS, broken, proc_root="/nonexistent", cgroup_root="/nonexistent",
                                 clock=self.clock.monotonic, wall_clock=self.clock.wall)
        for _ in range(5):
            target.sample()
            self.clock.now += 1
        row = target.record("t1", unix_ms(101), unix_ms(103), 10)
        leaves = [v for s in row["services"].values() for v in s.values()]
        leaves += list(row["postgres"].values()) + list(row["host"].values())
        self.assertEqual(set(leaves), {NOT_MEASURED})
        self.assertEqual(row["cpu_us_per_valid_op"], NOT_MEASURED)
        self.assertEqual(row["generator_saturated"], NOT_MEASURED)
        self.assertTrue(row["notes"])

    def test_counter_reset_inside_the_window_is_rejected(self):
        target = self.make()
        for cpu in (100, 200, 50, 80, 90):
            self.write("app", cpu=cpu)
            target.sample()
            self.clock.now += 1
        row = target.record("t1", unix_ms(100.5), unix_ms(103.5), 10)
        self.assertEqual(row["services"]["app"]["cpu_us"], NOT_MEASURED)
        self.assertEqual(row["cpu_us_per_valid_op"], NOT_MEASURED)
        self.assertIn("app.cpu_us: counter reset", row["notes"])
        self.assertEqual(row["services"]["postgres"]["cpu_us"], 0)

    def test_window_without_bracketing_samples_is_not_measured(self):
        target = self.make()
        self.run_linear(target, seconds=3)
        row = target.record("t1", unix_ms(99), unix_ms(102), 10)
        self.assertEqual(row["services"]["app"]["cpu_us"], NOT_MEASURED)

    def test_distant_bracketing_sample_is_not_interpolated(self):
        target = self.make()
        target.sample()
        self.clock.now += 60
        target.sample()
        row = target.record("t1", unix_ms(110), unix_ms(115), 10)
        self.assertEqual(row["services"]["app"]["cpu_us"], NOT_MEASURED)

    def test_wall_clock_step_during_the_window_rejects_everything(self):
        target = self.make()
        self.run_linear(target, seconds=4)
        self.clock.wall_step = 5.0
        for _ in range(3):
            target.sample()
            self.clock.now += 1
        row = target.record("t1", unix_ms(101), unix_ms(106), 10)
        self.assertEqual(row["services"]["app"]["cpu_us"], NOT_MEASURED)
        self.assertIn("wall clock discontinuity", row["notes"])

    def test_previous_window_or_trial_cannot_be_reused(self):
        target = self.make()
        self.run_linear(target)
        target.record("t1", unix_ms(101), unix_ms(104), 10)
        with self.assertRaises(ValueError):
            target.record("t1", unix_ms(105), unix_ms(107), 10)
        with self.assertRaises(ValueError):
            target.record("t2", unix_ms(103), unix_ms(107), 10)
        with self.assertRaises(ValueError):
            target.record("t3", unix_ms(108), unix_ms(108), 10)

    def test_start_discards_samples_of_an_earlier_run(self):
        target = self.make(interval=60.0)
        self.run_linear(target)
        target.start()
        target.stop()
        row = target.record("t1", unix_ms(102), unix_ms(105), 10)
        self.assertEqual(row["services"]["app"]["cpu_us"], NOT_MEASURED)

    def test_record_while_running_takes_the_closing_bracket(self):
        target = self.make(interval=60.0)
        target.start()
        self.addCleanup(target.stop)
        self.clock.now += 3
        self.write("app", cpu=3_000_000)
        row = target.record("t1", unix_ms(101), unix_ms(102), 10)
        self.assertEqual(row["services"]["app"]["cpu_us"], 1_000_000)
        with self.assertRaises(RuntimeError):
            target.start()

    def test_zero_valid_operations_have_no_cost_per_operation(self):
        target = self.make()
        self.run_linear(target)
        row = target.record("t1", unix_ms(102), unix_ms(105), 0)
        self.assertEqual(row["cpu_us_per_valid_op"], NOT_MEASURED)

    def test_generator_saturation(self):
        for rate, throttled, limits, expected in (
                (200_000, 0, {"loadgen": 1}, False),
                (900_000, 0, {"loadgen": 1}, True),
                (900_000, 0, {"loadgen": 2}, False),
                (900_000, 0, None, NOT_MEASURED)):
            with self.subTest(rate=rate, limits=limits):
                self.clock.now = 100.0
                target = self.make(limits=limits)
                self.run_linear(target, rates={"app": 1, "postgres": 1, "loadgen": rate}, throttled=throttled)
                row = target.record("t1", unix_ms(102), unix_ms(107), 10)
                self.assertIs(type(row["generator_saturated"]), type(expected))
                self.assertEqual(row["generator_saturated"], expected)

    def test_material_throttling_saturates_the_generator_below_its_cpu_limit(self):
        target = self.make(limits={"loadgen": 2})
        for step in range(8):
            self.write("loadgen", cpu=100_000 * step, throttled=100_000 * step)
            target.sample()
            self.clock.now += 1
        self.assertIs(target.record("t1", unix_ms(102), unix_ms(106), 10)["generator_saturated"], True)

    def test_container_ids_must_be_complete(self):
        for bad in ({"app": "abc"}, {"app": "../" + "a" * 61}, {}):
            with self.assertRaises(ValueError):
                self.make(ids=bad)

    def test_query_uses_the_postgres_18_checkpointer_view(self):
        self.assertIn("pg_stat_checkpointer", sampler.POSTGRES_SQL)
        self.assertNotIn("pg_stat_bgwriter", sampler.POSTGRES_SQL)


if __name__ == "__main__":
    unittest.main()
