"""TDD for the LOCAL_BARE_METAL_LAN resource samplers (Mac Generator and Linux SUT).

Samplers take an injected `sample` function, so the lifecycle (start, stop, error
capture, bounded sample count) is tested without a live host. Parsing of the SUT
probe format is tested on canned output.
"""

import threading
import time
import unittest

import local_lan_sampler as ls

SUT_LINE = (
    "T 1765951200123\n"
    "S cpu 100 0 50 800 0 0 0 0 0 0\n"
    "M MemAvailable 14672364\n"
    "M SwapTotal 4194300\n"
    "M SwapFree 4194300\n"
    "C rbbench-x-app-1 2000000 1288490188 1765951200123\n"
    "C rbbench-x-postgres-1 800000 858993459 1765951200124\n"
)


class SutLineTests(unittest.TestCase):
    def test_probe_line_yields_host_and_container_rows(self):
        sample = ls.parse_sut_probe(SUT_LINE)
        self.assertEqual(sample["t_unix_ms"], 1765951200123)
        self.assertEqual(sample["cpu_ticks"], [100, 0, 50, 800, 0, 0, 0, 0, 0, 0])
        self.assertEqual(sample["swap_total_bytes"], 4194300 * 1024)
        self.assertEqual(sample["containers"]["rbbench-x-app-1"]["usage_usec"], 2000000)
        self.assertEqual(sample["containers"]["rbbench-x-app-1"]["mem_bytes"], 1288490188)
        self.assertEqual(sample["containers"]["rbbench-x-app-1"]["t_unix_ms"], 1765951200123)

    def test_container_row_missing_a_counter_is_refused(self):
        with self.assertRaises(ValueError):
            ls.parse_sut_probe(SUT_LINE.replace("C rbbench-x-app-1 2000000 1288490188 1765951200123", "C rbbench-x-app-1 2000000 1288490188"))

    def test_malformed_probe_line_is_refused(self):
        with self.assertRaises(ValueError):
            ls.parse_sut_probe("not|a|probe")

    def test_container_memory_units_parse_mib_gib(self):
        self.assertEqual(ls.parse_mem_usage("800MiB / 4GiB"), 800 * 1024 ** 2)
        self.assertEqual(ls.parse_mem_usage("1.2GiB / 2GiB"), int(1.2 * 1024 ** 3))


class CpuDeltaTests(unittest.TestCase):
    def test_busy_percentage_from_two_proc_stat_samples(self):
        before = [100, 0, 50, 800, 0, 0, 0, 0, 0, 0]
        after = [200, 0, 100, 1000, 0, 0, 0, 0, 0, 0]
        result = ls.cpu_busy_pct(before, after)
        # busy = total delta minus idle delta; idle delta 200 of total 350 -> busy 42.86%
        self.assertAlmostEqual(result, 100 * (350 - 200) / 350, places=2)

    def test_non_advancing_counters_are_refused(self):
        same = [1, 0, 1, 1, 0, 0, 0, 0, 0, 0]
        with self.assertRaises(ValueError):
            ls.cpu_busy_pct(same, same)


class SamplerLifecycleTests(unittest.TestCase):
    def test_collects_samples_until_stopped_and_reports_count(self):
        counter = {"n": 0}

        def sample():
            counter["n"] += 1
            return {"n": counter["n"]}

        sampler = ls.Sampler(sample, interval=0.01)
        sampler.start()
        time.sleep(0.12)
        rows = sampler.stop()
        self.assertGreaterEqual(len(rows), 3)
        self.assertEqual(rows[0]["n"], 1)

    def test_sampling_error_is_recorded_and_fails_the_window(self):
        def boom():
            raise OSError("probe unavailable")

        sampler = ls.Sampler(boom, interval=0.01)
        sampler.start()
        time.sleep(0.05)
        rows = sampler.stop()
        self.assertEqual(rows, [])
        with self.assertRaises(ValueError):
            sampler.require_window(minimum=1)

    def test_an_unexpected_sampling_fault_fails_the_window_instead_of_truncating_it(self):
        calls = []
        faulted = threading.Event()

        def faults_after_two_samples():
            calls.append(1)
            if len(calls) > 2:
                faulted.set()
                raise IndexError("row out of range")
            return {"ok": 1}

        sampler = ls.Sampler(faults_after_two_samples, interval=0.01)
        sampler.start()
        self.assertTrue(faulted.wait(timeout=5))
        sampler.stop()
        with self.assertRaisesRegex(ValueError, "IndexError: row out of range"):
            sampler.require_window(minimum=2)

    def test_a_probe_still_running_at_stop_fails_the_window(self):
        calls = []
        entered = threading.Event()
        release = threading.Event()

        def stalls_on_second_sample():
            calls.append(1)
            if len(calls) == 1:
                return {"ok": 1}
            entered.set()
            release.wait(timeout=5)
            return {"ok": 2}

        sampler = ls.Sampler(stalls_on_second_sample, interval=0.01, join_timeout=0.05)
        sampler.start()
        self.assertTrue(entered.wait(timeout=5))
        sampler.stop()
        try:
            with self.assertRaisesRegex(ValueError, "still running"):
                sampler.require_window(minimum=1)
        finally:
            release.set()

    def test_stop_is_idempotent_and_joins_the_thread(self):
        sampler = ls.Sampler(lambda: {"ok": 1}, interval=0.01)
        sampler.start()
        sampler.stop()
        sampler.stop()
        self.assertFalse(any(t.name == sampler.thread_name and t.is_alive() for t in threading.enumerate()))

    def test_window_requires_minimum_sample_coverage(self):
        sampler = ls.Sampler(lambda: {"ok": 1}, interval=0.2)
        sampler.start()
        time.sleep(0.05)
        sampler.stop()
        with self.assertRaises(ValueError):
            sampler.require_window(minimum=8)


class NativeProcessParseTests(unittest.TestCase):
    PROBE = ("T 1000\nS cpu 100 0 100 800 0 0 0 0 0 0\nM MemAvailable 8000000\n"
             "M SwapTotal 0\nM SwapFree 0\nP 500\nN 2048 0\n")

    def test_native_process_row_is_accepted_without_container_rows(self):
        import local_lan_sampler as sampler

        sample = sampler.parse_sut_probe(self.PROBE)
        self.assertEqual(sample["process"], {"ticks": 500, "rss_bytes": 2048 * 1024, "swap_bytes": 0})
        self.assertEqual(sample["containers"], {})

    def test_probe_with_neither_containers_nor_a_process_is_refused(self):
        import local_lan_sampler as sampler

        bare = self.PROBE.replace("P 500\n", "").replace("N 2048 0\n", "")
        with self.assertRaises(ValueError):
            sampler.parse_sut_probe(bare)


if __name__ == "__main__":
    unittest.main()
