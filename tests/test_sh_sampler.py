import json
import pathlib
import sys
import tempfile
import time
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
        target = sampler.Sampler(options.pop("ids", IDS), options.pop("pg", lambda sql: json.dumps(self.pg)),
                                 interval=3600.0, proc_root=self.proc, cgroup_root=self.cgroup,
                                 clock=self.clock.monotonic, wall_clock=self.clock.wall, clock_ticks=100, **options)
        self.addCleanup(target.stop)
        return target

    def burn(self, step, rates=None, throttled=0):
        """State after `step` seconds in which every service burned `rate` CPU microseconds per second."""
        for service, rate in (rates or {"app": 1_000_000, "postgres": 500_000, "loadgen": 200_000}).items():
            self.write(service, cpu=rate * step, throttled=throttled * step, read=4096 * step, written=8192 * step,
                       memory=1000 + step)
        self.write_steal(step * 10)
        self.pg.update(wal_position=1000 + 700 * step, active_connections=step, checkpoints=3 + step)

    def run_linear(self, target, seconds=10, **load):
        """start() at 100 s, one background sample per second in between, stop() at 100 + seconds."""
        self.burn(0, **load)
        target.start()
        for step in range(1, seconds + 1):
            self.clock.now += 1.0
            self.burn(step, **load)
            if step < seconds:
                target.sample()
        target.stop()

    def test_counters_are_the_difference_of_the_two_bracketing_samples(self):
        target = self.make()
        self.run_linear(target)
        row = target.record("t1", unix_ms(102.5), unix_ms(107.5), 1000)
        self.assertEqual(row["services"]["app"]["cpu_us"], 10_000_000)
        self.assertEqual(row["services"]["postgres"]["cpu_us"], 5_000_000)
        self.assertEqual(row["services"]["app"]["io_read_bytes"], 40960)
        self.assertEqual(row["services"]["app"]["io_write_bytes"], 81920)
        self.assertEqual(row["cpu_us_per_valid_op"], 15000)
        self.assertEqual(row["postgres"]["wal_bytes"], 7000)
        self.assertEqual(row["postgres"]["checkpoints"], 10)
        self.assertEqual(row["host"]["steal_us"], 1_000_000)

    def test_window_stays_the_generator_window_and_the_sampled_interval_is_recorded(self):
        target = self.make()
        self.run_linear(target)
        row = target.record("t1", unix_ms(102.5), unix_ms(107.5), 1000)
        self.assertEqual(row["window"], {"start_unix_ms": unix_ms(102.5), "end_unix_ms": unix_ms(107.5)})
        self.assertEqual(row["interval"], {"start_unix_ms": unix_ms(100), "end_unix_ms": unix_ms(110)})

    def test_an_uneven_load_is_never_interpolated(self):
        target = self.make()
        target.start()
        self.clock.now += 1
        target.sample()
        self.clock.now += 1
        self.write("app", cpu=777)
        self.clock.now += 1
        target.stop()
        row = target.record("t1", unix_ms(101.5), unix_ms(101.6), 1)
        self.assertEqual(row["services"]["app"]["cpu_us"], 777)

    def test_brackets_alone_are_enough_for_counters_and_gauges(self):
        target = self.make()
        self.run_linear(target, seconds=1)
        row = target.record("t1", unix_ms(100.2), unix_ms(100.8), 10)
        self.assertEqual(row["samples"], 2)
        self.assertEqual(row["services"]["app"]["cpu_us"], 1_000_000)
        self.assertEqual(row["services"]["app"]["memory_current_max"], 1001)

    def test_gauges_use_every_sample_of_the_interval(self):
        target = self.make()
        target.start()
        self.clock.now += 1
        self.write("app", cpu=0, memory=5000)
        self.pg.update(active_connections=9)
        target.sample()
        self.clock.now += 1
        self.write("app", cpu=0, memory=2000)
        self.pg.update(active_connections=1, database_bytes=6000)
        target.stop()
        row = target.record("t1", unix_ms(100.5), unix_ms(101.5), 1000)
        self.assertEqual(row["samples"], 3)
        self.assertEqual(row["services"]["app"]["memory_current_max"], 5000)
        self.assertEqual(row["services"]["app"]["memory_peak"], 9000)
        self.assertEqual(row["services"]["app"]["anon_max"], 2500)
        self.assertEqual(row["postgres"]["active_connections_max"], 9)
        self.assertEqual(row["postgres"]["database_bytes"], 6000)

    def test_absent_replication_is_not_measured_rather_than_zero(self):
        target = self.make()
        self.run_linear(target)
        row = target.record("t1", unix_ms(102), unix_ms(107), 10)
        self.assertEqual(row["postgres"]["replication_lag_bytes_max"], NOT_MEASURED)

    def test_invisible_cgroups_and_failing_postgres_are_not_measured(self):
        def broken(sql):
            raise OSError("no database")
        target = sampler.Sampler(IDS, broken, interval=3600.0, proc_root="/nonexistent", cgroup_root="/nonexistent",
                                 clock=self.clock.monotonic, wall_clock=self.clock.wall)
        target.start()
        self.clock.now += 4
        target.stop()
        row = target.record("t1", unix_ms(101), unix_ms(103), 10)
        leaves = [v for s in row["services"].values() for v in s.values()]
        leaves += list(row["postgres"].values()) + list(row["host"].values())
        self.assertEqual(set(leaves), {NOT_MEASURED})
        self.assertEqual(row["cpu_us_per_valid_op"], NOT_MEASURED)
        self.assertEqual(row["generator_saturated"], NOT_MEASURED)
        self.assertTrue(row["notes"])

    def test_missing_bracketing_postgres_sample_is_not_replaced_by_a_later_one(self):
        answers = iter([OSError("busy"), None, None])

        def flaky(sql):
            answer = next(answers)
            if answer:
                raise answer
            return json.dumps(self.pg)
        target = self.make(pg=flaky)
        self.run_linear(target, seconds=2)
        row = target.record("t1", unix_ms(100.5), unix_ms(101.5), 10)
        self.assertEqual(row["postgres"]["wal_bytes"], NOT_MEASURED)
        self.assertEqual(row["postgres"]["active_connections_max"], 2)
        self.assertIn("postgres.wal_bytes: no bracketing sample", row["notes"])
        self.assertEqual(row["services"]["app"]["cpu_us"], 2_000_000)

    def test_counter_reset_inside_the_interval_is_rejected(self):
        target = self.make()
        self.write("app", cpu=100)
        target.start()
        for cpu in (200, 50, 180):
            self.clock.now += 1
            self.write("app", cpu=cpu)
            target.sample()
        target.stop()
        row = target.record("t1", unix_ms(100.5), unix_ms(102.5), 10)
        self.assertEqual(row["services"]["app"]["cpu_us"], NOT_MEASURED)
        self.assertEqual(row["cpu_us_per_valid_op"], NOT_MEASURED)
        self.assertIn("app.cpu_us: counter reset", row["notes"])
        self.assertEqual(row["services"]["postgres"]["cpu_us"], 0)

    def test_window_outside_the_bracketing_samples_is_not_measured(self):
        for window in ((99, 102), (101, 104)):
            with self.subTest(window=window):
                self.clock.now = 100.0
                target = self.make()
                self.run_linear(target, seconds=3)
                row = target.record("t1", unix_ms(window[0]), unix_ms(window[1]), 10)
                self.assertEqual(row["services"]["app"]["cpu_us"], NOT_MEASURED)
                self.assertEqual(row["services"]["app"]["memory_current_max"], NOT_MEASURED)
                self.assertEqual(row["postgres"]["wal_bytes"], NOT_MEASURED)
                self.assertEqual(row["generator_saturated"], NOT_MEASURED)
                self.assertIn("window is not inside the sampled interval", row["notes"])

    def test_wall_clock_step_during_the_interval_rejects_everything(self):
        target = self.make()
        target.start()
        self.clock.now += 3
        self.clock.wall_step = 5.0
        target.stop()
        row = target.record("t1", unix_ms(101), unix_ms(102), 10)
        self.assertEqual(row["services"]["app"]["cpu_us"], NOT_MEASURED)
        self.assertIn("wall clock discontinuity", row["notes"])

    def test_an_interval_belongs_to_one_trial(self):
        target = self.make()
        self.run_linear(target)
        target.record("t1", unix_ms(101), unix_ms(104), 10)
        with self.assertRaises(RuntimeError):
            target.record("t2", unix_ms(105), unix_ms(107), 10)
        self.run_linear(target)
        with self.assertRaises(ValueError):
            target.record("t1", unix_ms(111), unix_ms(112), 10)
        with self.assertRaises(ValueError):
            target.record("t3", unix_ms(112), unix_ms(112), 10)
        self.assertEqual(target.record("t3", unix_ms(111), unix_ms(112), 10)["services"]["app"]["cpu_us"], 10_000_000)

    def test_record_needs_both_bracketing_samples(self):
        target = self.make()
        with self.assertRaises(RuntimeError):
            target.record("t1", unix_ms(101), unix_ms(102), 10)
        target.start()
        with self.assertRaises(RuntimeError):
            target.start()
        with self.assertRaises(RuntimeError):
            target.record("t1", unix_ms(101), unix_ms(102), 10)

    def test_postgres_queries_of_the_brackets_stay_outside_the_cpu_interval(self):
        """The opening query runs before, the closing query after, the cgroup samples of the brackets."""
        burned = [0]

        def costly(sql):
            burned[0] += 1000
            self.write("postgres", cpu=burned[0])
            return json.dumps(self.pg)
        target = self.make(pg=costly)
        target.start()
        self.clock.now += 2
        target.stop()
        row = target.record("t1", unix_ms(100.5), unix_ms(101.5), 10)
        self.assertEqual(row["services"]["postgres"]["cpu_us"], 0)

    def test_background_threads_sample_between_the_brackets(self):
        target = sampler.Sampler(IDS, lambda sql: json.dumps(self.pg), interval=0.01, proc_root=self.proc,
                                 cgroup_root=self.cgroup)
        target.start()
        time.sleep(0.2)
        target.stop()
        now = round(time.time() * 1000)
        self.assertGreater(target.record("t1", now - 100, now - 50, 1)["samples"], 2)

    def test_zero_valid_operations_have_no_cost_per_operation(self):
        target = self.make()
        self.run_linear(target)
        row = target.record("t1", unix_ms(102), unix_ms(105), 0)
        self.assertEqual(row["cpu_us_per_valid_op"], NOT_MEASURED)

    def test_generator_saturation_is_judged_against_the_generator_window(self):
        for rate, limits, expected in ((200_000, {"loadgen": 1}, False), (900_000, {"loadgen": 1}, True),
                                       (900_000, {"loadgen": 4}, False), (900_000, None, NOT_MEASURED)):
            with self.subTest(rate=rate, limits=limits):
                self.clock.now = 100.0
                target = self.make(limits=limits)
                self.run_linear(target, rates={"app": 1, "postgres": 1, "loadgen": rate})
                row = target.record("t1", unix_ms(102), unix_ms(107), 10)
                self.assertIs(type(row["generator_saturated"]), type(expected))
                self.assertEqual(row["generator_saturated"], expected)

    def test_material_throttling_saturates_the_generator_below_its_cpu_limit(self):
        target = self.make(limits={"loadgen": 2})
        self.run_linear(target, seconds=8, rates={"loadgen": 100_000}, throttled=100_000)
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
