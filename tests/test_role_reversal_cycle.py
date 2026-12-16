"""Behaviour of run_cycle.sh against two fake hosts: what load is ever dispatched.

The real script runs. Remote commands execute in per-host sandboxes, and a
"workload" is only a line in dispatch.log (see role_reversal_fakes.py).
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "diagnostics" / "role_reversal")]

import role_reversal_fakes as fakes
import test_exploratory_trial as t
import test_role_reversal as base

SCRIPT = ROOT / "diagnostics" / "role_reversal" / "run_cycle.sh"
# Scenarios are independent, each with its own hosts; CI has a five minute limit.
WORKERS = min(4, os.cpu_count() or 1)
WARMUP_ONLY = ["a warmup"]
CYCLE_A = ["a warmup", "a trial"]
STOPPED_CAMPAIGN = "role-reversal/ledger"
CAMPAIGN = "role-reversal/campaigns/campaign-2"


class Hosts:
    def __init__(self, directory, receipts):
        self.root = fakes.build_world(directory, receipts)
        self.ledger = self.root / "generator" / "rb-exec" / CAMPAIGN / "ledger"

    def environment(self, scenario):
        (self.root / "scenario.json").write_text(json.dumps(scenario))
        return {"PATH": f"{self.root / 'operator'}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self.root),
               "FAKE_ROOT": str(self.root), "SUT_SSH": "sut-alias",
               "GEN_SSH": "gen-alias", "SUT_IP": fakes.SUT_IP, "GEN_IP": fakes.GEN_IP,
               "SUT_PUBLIC_IP": fakes.PUBLIC_IP, "PROJECT": fakes.PROJECT,
               "AUTHORIZED_COMMIT": base.COMMIT}

    def cycle(self, name, operator_env=None, **scenario):
        env = {**self.environment(scenario), **(operator_env or {})}
        done = subprocess.run(["bash", str(SCRIPT), name], env=env, cwd=self.root, capture_output=True,
                              text=True, timeout=240)
        return done.returncode, done.stdout + done.stderr

    def interrupted(self, name, signum, ready=None, pending=None, **scenario):
        """Signal the operator's process group, as a terminal does, once load is in flight."""
        log = self.root / "interrupted.log"
        with open(log, "w") as out:
            process = subprocess.Popen(
                ["bash", str(SCRIPT), name], env=self.environment(scenario), cwd=self.root, stdout=out,
                stderr=out, start_new_session=True,
                preexec_fn=as_typed_at_a_terminal)
            deadline = time.monotonic() + 120
            while not (ready or self.dispatched)() and time.monotonic() < deadline:
                time.sleep(0.05)
            os.killpg(process.pid, signum)
            code = process.wait(timeout=240)
        # Remote work outlives the signal; let it finish before the hosts are removed.
        pending = pending or (("generator", "a/warmup/run/diagnostic-receipt.json"),
                              ("generator", "a/warmup/sample.exit"), ("sut", "a/warmup/sample.exit"))
        while not all(self.files(*one) for one in pending) and time.monotonic() < deadline:
            time.sleep(0.05)
        return code, log.read_text()

    def dispatched(self):
        log = self.root / "dispatch.log"
        return log.read_text().splitlines() if log.is_file() else []

    def files(self, role, pattern):
        return sorted((self.root / role / "rb-exec" / CAMPAIGN / "run").glob(pattern))


def as_typed_at_a_terminal():
    """A shell cannot trap a signal that was already ignored when it started."""
    for signum in (signal.SIGINT, signal.SIGQUIT):
        signal.signal(signum, signal.SIG_DFL)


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

    def each_stops_for(self, cases):
        """Each case stops before any load, at the stated step and for the stated reason."""
        scenarios = [scenario for scenario, _ in cases]
        for (scenario, reasons), (_, hosts, code, output) in zip(cases, self.run_each(scenarios)):
            with self.subTest(**scenario):
                self.check_stopped(hosts, code, output, [])
                for reason in reasons:
                    self.assertIn(reason, output)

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


class HostCaptureTests(CycleCase):
    """The official capture refuses this SUT with exit 2; only that exact answer is admitted."""

    def test_the_expected_refusal_reaches_diagnostic_admission(self):
        hosts = self.hosts()
        code, output = hosts.cycle("a")
        self.assertEqual((code, hosts.dispatched()), (0, CYCLE_A), output)
        receipt = json.loads(hosts.files("generator", "a/fresh-sut.json")[0].read_text())
        self.assertEqual((receipt["status"], receipt["issues"]),
                         ("BLOCKED", ["CPU_CAPACITY", "MEMORY_CAPACITY"]))
        self.assertIn("capture exits: SUT 2, Generator 0", output)
        self.assertIn("gate receipts passed", output)

    def test_a_refusal_without_a_complete_fresh_receipt_is_rejected(self):
        gate, sut_gate = "STOP: host receipts not admitted", "STOP: SUT identity does not match"
        self.each_stops_for([
            ({"capture_sut": "no_receipt"}, ["capture exits: SUT 2", "STOP: SUT receipt copy"]),
            ({"capture_sut": "incomplete"}, [gate, "host evidence shape mismatch"]),
            ({"capture_sut": "truncated"}, [gate, "JSONDecodeError"]),
            ({"capture_sut": "stale"}, [gate, "stale or invalid host window"]),
            ({"capture_sut": "other_session"}, [gate, "host evidence session mismatch"]),
            ({"capture_sut": "wrong_commit"}, [gate, "host evidence session mismatch"]),
            ({"capture_sut": "other_machine"}, ["gate receipts passed", sut_gate]),
        ])

    def test_any_further_admission_issue_is_rejected(self):
        gate = "STOP: host receipts not admitted"
        generator = "STOP: Generator host capture exit 2, expected 0"
        self.each_stops_for([
            ({"capture_sut": "extra_issue"}, [gate, "SUT fails a condition other than capacity"]),
            ({"capture_sut": "below_floor"}, [gate, "SUT below the diagnostic floor"]),
            ({"capture_sut": "passes_capacity"},
             ["STOP: SUT host capture exit 0, expected the official refusal (2)"]),
            ({"capture_generator": "extra_issue"}, [generator]),
            ({"capture_generator": "no_receipt"}, [generator]),
            ({"capture_generator": "other_machine"},
             ["gate receipts passed", "STOP: Generator identity does not match"]),
        ])

    def test_a_transport_failure_is_rejected(self):
        self.each_stops_for([
            ({"ssh_drops_capture": "sut"}, ["STOP: SUT host capture exit 255"]),
            ({"ssh_never_connects_capture": "sut"}, ["STOP: SUT host capture exit 255"]),
            ({"ssh_drops_capture": "generator"}, ["STOP: Generator host capture exit 255"]),
        ])

    def test_an_interrupted_capture_is_rejected(self):
        for signum in (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                hosts = self.hosts()
                code, output = hosts.interrupted(
                    "a", signum, capture_sut="hold",
                    ready=lambda: (hosts.root / "capturing-sut").is_file(),
                    pending=(("sut", "a/fresh-sut.json"),))
                self.check_stopped(hosts, code, output, [])
                self.assertIn("STOP: interrupted by operator", output)
                self.assertTrue((hosts.ledger / "STOPPED").is_file(), output)


class CampaignIdentityTests(CycleCase):
    """A second campaign beside the stopped one, bound to the authorized revision."""

    def test_the_stopped_first_campaign_is_left_untouched(self):
        hosts = self.hosts()
        old = hosts.root / "generator" / "rb-exec" / STOPPED_CAMPAIGN
        old.mkdir()
        (old / "STOPPED").write_text("cycle a: SUT host receipt\n")
        state = lambda: [(p.name, p.read_text(), p.stat().st_mtime_ns) for p in sorted(old.iterdir())]
        before = state()
        code, output = hosts.cycle("a")
        self.assertEqual((code, state()), (0, before), output)

    def test_an_unauthorized_revision_changes_nothing(self):
        for operator_env in ({"AUTHORIZED_COMMIT": "8" * 40}, {"AUTHORIZED_COMMIT": ""}):
            with self.subTest(**operator_env):
                hosts = self.hosts()
                code, output = hosts.cycle("a", operator_env=operator_env)
                self.assertNotEqual(code, 0, output)
                self.assertEqual((hosts.dispatched(), hosts.files("generator", "a")), ([], []), output)
                self.assertFalse((hosts.ledger / "STOPPED").exists(), output)

    def test_cycle_b_must_run_the_revision_that_ran_cycle_a(self):
        hosts = self.hosts()
        code, output = hosts.cycle("a")
        self.assertEqual(code, 0, output)
        code, output = hosts.cycle("b", operator_env={"AUTHORIZED_COMMIT": "8" * 40},
                                   checkout_commit="8" * 40)
        self.assertNotEqual(code, 0, output)
        self.assertEqual(hosts.dispatched(), CYCLE_A, output)


class NoTrialAfterAFailedWarmupTests(CycleCase):
    def test_failed_warmup_capture(self):
        self.each_stops(WARMUP_ONLY, [{"capture_fail": "warmup"}])

    def test_failed_or_missing_sampler_receipts(self):
        self.each_stops(WARMUP_ONLY, [{"sample_fail_sut": "warmup"}, {"sample_fail_generator": "warmup"},
                                      {"sample_missing_sut": "warmup"}, {"sample_short_generator": "warmup"},
                                      {"net_fail_sut": "warmup"}, {"ping_fail": True},
                                      {"pg_error": "warmup"}])

    def test_evidence_that_misses_the_measured_window(self):
        self.each_stops(WARMUP_ONLY, [{"sample_short_sut": "warmup"}, {"ping_outside_window": True},
                                      {"net_short": "warmup"}, {"capture_short": "warmup"}])

    def test_a_copy_that_reports_failure_stops(self):
        self.each_stops(WARMUP_ONLY, [{"copy_fail": "sample-sut.jsonl.pg"}, {"copy_fail": "sut-capture.json"}])

    def test_a_failure_that_drops_do_not_explain_is_not_a_performance_result(self):
        self.each_stops(WARMUP_ONLY, [{"unexplained_exit": "warmup"}, {"nothing_completed": "warmup"}])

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
                             {"generator_serving": True}, {"leftover": True}, {"wrong_image": True},
                             {"public_reachable": "generator"}, {"docker_ps_fails": "generator"},
                             {"docker_ps_fails": "sut"}])

    def test_a_proxy_setting_cannot_make_the_public_address_look_closed(self):
        hosts = self.hosts()
        code, output = hosts.cycle("a", operator_env={"http_proxy": "http://127.0.0.1:9"},
                                   public_reachable="operator")
        self.check_stopped(hosts, code, output, [])


class InterruptTests(CycleCase):
    def test_an_operator_interrupt_sends_no_further_load(self):
        for signum in (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                hosts = self.hosts()
                code, output = hosts.interrupted("a", signum, hold_workload="warmup",
                                                 hold_observers="warmup")
                self.check_stopped(hosts, code, output, WARMUP_ONLY)
                self.assertTrue((hosts.ledger / "STOPPED").is_file(), output)
                self.assertEqual(hosts.files("generator", "a/user.token"), [], output)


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

    def test_server_logs_are_kept_when_the_workload_wrote_no_summary(self):
        hosts, output = self.assert_stops(WARMUP_ONLY, summary_missing="warmup")
        self.assertEqual(len(hosts.files("sut", "a/warmup/server.jsonl")), 1, output)

    def test_a_stop_after_load_still_verifies_the_fixture_and_removes_the_token(self):
        hosts, output = self.assert_stops(WARMUP_ONLY, capture_fail="warmup")
        self.assertEqual(len(hosts.files("sut", "a/post-*.json")), 2, output)
        self.assertEqual(len(hosts.files("sut", "a/warmup/server.jsonl")), 1, output)
        self.assertEqual(hosts.files("generator", "a/user.token"), [], output)


if __name__ == "__main__":
    unittest.main()
