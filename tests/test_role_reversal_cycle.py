"""Behaviour of run_cycle.sh against two fake hosts: what load is ever dispatched.

The real script runs. Remote commands execute in per-host sandboxes, and a
"workload" is only a line in dispatch.log (see role_reversal_fakes.py).
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "diagnostics" / "role_reversal")]

import role_reversal_fakes as fakes
import test_exploratory_trial as t

SCRIPT = ROOT / "diagnostics" / "role_reversal" / "run_cycle.sh"
# Scenarios are independent, each with its own hosts; CI has a five minute limit.
WORKERS = min(4, os.cpu_count() or 1)
WARMUP_ONLY = ["a warmup"]
CYCLE_A = ["a warmup", "a trial"]


class Hosts:
    def __init__(self, directory, receipts):
        self.root = fakes.build_world(directory, receipts)
        self.ledger = self.root / "generator" / "rb-exec" / "role-reversal" / "ledger"

    def cycle(self, name, **scenario):
        (self.root / "scenario.json").write_text(json.dumps(scenario))
        env = {"PATH": f"{self.root / 'operator'}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self.root),
               "FAKE_ROOT": str(self.root), "SUT_SSH": "sut-alias",
               "GEN_SSH": "gen-alias", "SUT_IP": fakes.SUT_IP, "GEN_IP": fakes.GEN_IP,
               "SUT_PUBLIC_IP": fakes.PUBLIC_IP, "PROJECT": fakes.PROJECT}
        done = subprocess.run(["bash", str(SCRIPT), name], env=env, cwd=self.root, capture_output=True,
                              text=True, timeout=240)
        return done.returncode, done.stdout + done.stderr

    def dispatched(self):
        log = self.root / "dispatch.log"
        return log.read_text().splitlines() if log.is_file() else []

    def files(self, role, pattern):
        return sorted((self.root / role / "rb-exec" / "role-reversal" / "run").glob(pattern))


class CycleCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.receipts = t.failed_link_receipts()

    def hosts(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Hosts(directory.name, self.receipts)

    def check_stopped(self, hosts, code, output, expected_dispatch):
        self.assertNotEqual(code, 0, output)
        self.assertEqual(hosts.dispatched(), expected_dispatch, output)
        self.assertFalse((hosts.ledger / "a.complete").exists(), output)

    def assert_stops(self, expected_dispatch, **scenario):
        hosts = self.hosts()
        code, output = hosts.cycle("a", **scenario)
        self.check_stopped(hosts, code, output, expected_dispatch)
        return hosts, output

    def run_each(self, scenarios):
        """Cycle a once per scenario; yields (scenario, hosts, exit code, output)."""
        hosts = [self.hosts() for _ in scenarios]
        with ThreadPoolExecutor(WORKERS) as pool:
            results = list(pool.map(lambda one, scenario: one.cycle("a", **scenario), hosts, scenarios))
        for scenario, one, (code, output) in zip(scenarios, hosts, results):
            yield scenario, one, code, output

    def each_stops(self, expected_dispatch, scenarios):
        for scenario, hosts, code, output in self.run_each(scenarios):
            with self.subTest(**scenario):
                self.check_stopped(hosts, code, output, expected_dispatch)


class CleanCycleTests(CycleCase):
    def test_clean_cycles_run_in_order_and_record_completion(self):
        hosts = self.hosts()
        code, output = hosts.cycle("a")
        self.assertEqual((code, hosts.dispatched()), (0, CYCLE_A), output)
        self.assertTrue((hosts.ledger / "a.complete").is_file(), output)
        code, output = hosts.cycle("b")
        self.assertEqual((code, hosts.dispatched()[2:]), (0, ["b warmup", "b trial"]), output)

    def test_a_performance_only_failure_is_recorded_and_the_trial_still_runs(self):
        hosts = self.hosts()
        code, output = hosts.cycle("a", drops="warmup")
        self.assertEqual((code, hosts.dispatched()), (0, CYCLE_A), output)
        journal = json.loads(hosts.files("generator", "a/warmup/run/diagnostic-receipt.json")[0].read_text())
        self.assertEqual(journal["status"], "FAILED_RECORDED")


class NoTrialAfterAFailedWarmupTests(CycleCase):
    def test_failed_warmup_capture(self):
        self.each_stops(WARMUP_ONLY, [{"capture_fail": "warmup"}])

    def test_failed_or_missing_sampler_receipts(self):
        self.each_stops(WARMUP_ONLY, [{"sample_fail_sut": "warmup"}, {"sample_fail_generator": "warmup"},
                                      {"sample_missing_sut": "warmup"}, {"sample_short_generator": "warmup"},
                                      {"net_fail_sut": "warmup"}, {"ping_fail": True},
                                      {"pg_error": "warmup"}])

    def test_failed_final_admission(self):
        self.each_stops(WARMUP_ONLY, [{"final_admission": "warmup"}, {"evidence_invalid": "warmup"}])

    def test_missing_mandatory_artifacts(self):
        self.each_stops(WARMUP_ONLY, [{"capture_missing": "warmup"}, {"receipt_missing": "warmup"}])

    def test_invalid_responses_and_evidence_that_does_not_validate(self):
        self.each_stops(WARMUP_ONLY, [{"invalid": "warmup"}, {"capture_invalid": "warmup"}])


class ClockTests(CycleCase):
    def test_unusable_clock_evidence_stops_before_any_load(self):
        self.each_stops([], [{"clock_sut": "command_missing"}, {"clock_sut": "fail"},
                             {"clock_sut": "empty"}, {"clock_generator": "malformed"},
                             {"clock_generator": "unsynchronised"}, {"clock_sut": "large_offset"},
                             {"clock_sut": "not_finite"}])

    def test_the_clock_is_checked_again_at_later_boundaries(self):
        # Call 1 is before the warm-up, call 2 after it.
        self.each_stops(WARMUP_ONLY, [{"clock_sut": "fail", "clock_from_call": 2},
                                      {"clock_generator": "unsynchronised", "clock_from_call": 3}])


class ContainmentTests(CycleCase):
    def test_containment_or_identity_faults_stop_before_any_load(self):
        self.each_stops([], [{"public_reachable": True}, {"public_curl_error": True},
                             {"wrong_public_ip": True}, {"extra_listener": True},
                             {"generator_serving": True}, {"leftover": True}, {"wrong_image": True}])


class CampaignStopTests(CycleCase):
    def assert_b_refused(self, hosts):
        before = hosts.dispatched()
        code, output = hosts.cycle("b")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(hosts.dispatched(), before, output)

    def test_cycle_b_is_refused_after_a_fatal_cycle_a(self):
        scenarios = [{"capture_fail": "warmup"}, {"post_scan_fail": True}, {"pre_scan_fail": True},
                     {"invalid": "trial"}]
        for scenario, hosts, code, output in self.run_each(scenarios):
            with self.subTest(**scenario):
                self.assertNotEqual(code, 0, output)
                self.assertTrue((hosts.ledger / "STOPPED").is_file(), output)
                self.assert_b_refused(hosts)

    def test_cycle_b_is_refused_when_cycle_a_never_completed(self):
        hosts = self.hosts()
        self.assert_b_refused(hosts)
        self.assertEqual(hosts.dispatched(), [])

    def test_a_stop_after_load_still_verifies_the_fixture_and_removes_the_token(self):
        hosts, output = self.assert_stops(WARMUP_ONLY, capture_fail="warmup")
        self.assertEqual(len(hosts.files("sut", "a/post-*.json")), 2, output)
        self.assertEqual(len(hosts.files("sut", "a/warmup/server.jsonl")), 1, output)
        self.assertEqual(hosts.files("generator", "a/user.token"), [], output)


if __name__ == "__main__":
    unittest.main()
