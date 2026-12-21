import os
import unittest
from pathlib import Path

os.environ.setdefault("RUXBASE_LAN_CONFIG", str(Path(__file__).with_name("lan_config.example.json")))

import lan_runner as lr

PING_OUTPUT = """--- 192.0.2.61 ping statistics ---
10 packets transmitted, 10 packets received, 0.0% packet loss
round-trip min/avg/max/stddev = 3.156/3.776/4.789/0.406 ms
"""
TRIAL = {"index": 7, "workload": "query", "rate": 250, "repetition": 1, "position": 2,
         "revision": "candidate", "seconds": 10}


class PingTest(unittest.TestCase):
    def test_parses_macos_round_trip_statistics(self):
        self.assertEqual(lr.parse_ping_stats(PING_OUTPUT),
                         {"min_ms": 3.156, "avg_ms": 3.776, "max_ms": 4.789, "stddev_ms": 0.406})

    def test_refuses_output_without_statistics(self):
        with self.assertRaisesRegex(ValueError, "no ping statistics"):
            lr.parse_ping_stats("100% packet loss")


class TrialRecordTest(unittest.TestCase):
    def test_record_keeps_the_block_identity_and_status(self):
        rec = lr.build_trial_record(TRIAL, {"verified": True}, {"ok": 1}, {"status": "SETTLED"},
                                    {"status": "SETTLED"}, {"avg_ms": 3.0}, {"status": "UNAVAILABLE"},
                                    "DIAGNOSTIC_PASS")
        self.assertEqual((rec["workload"], rec["rate"], rec["revision"], rec["position"]),
                         ("query", 250, "candidate", 2))
        self.assertEqual(rec["status"], "DIAGNOSTIC_PASS")

    def test_record_never_stores_tokens_or_passwords(self):
        rec = lr.build_trial_record(TRIAL, {}, {}, {}, {}, {}, {}, "DIAGNOSTIC_PASS")
        text = repr(rec).lower()
        self.assertNotIn("token", text)
        self.assertNotIn("password", text)



class RestoreVerificationTest(unittest.TestCase):
    def test_accepts_only_a_verified_restore(self):
        self.assertEqual(lr.parse_restore('{"status": "RESTORED_AND_SCAN_MATCHED"}')["status"],
                         "RESTORED_AND_SCAN_MATCHED")

    def test_refuses_an_unverified_restore(self):
        with self.assertRaisesRegex(ValueError, "did not verify"):
            lr.parse_restore('{"status": "SCAN_MISMATCH"}')


if __name__ == "__main__":
    unittest.main()


class SampleCoverageTest(unittest.TestCase):
    WINDOW = {"start_unix_ms": 10_000, "end_unix_ms": 20_000}

    def test_covering_samples_pass(self):
        samples = [{"wall_ms": 8_000}, {"wall_ms": 19_000}, {"wall_ms": 27_000}]
        self.assertTrue(lr.coverage_ok(samples, self.WINDOW))

    def test_samples_that_end_before_the_window_fail(self):
        samples = [{"wall_ms": 1_000}, {"wall_ms": 9_000}]
        self.assertFalse(lr.coverage_ok(samples, self.WINDOW))

    def test_no_samples_fail(self):
        self.assertFalse(lr.coverage_ok([], self.WINDOW))

    def test_sampler_names_are_unique_per_campaign_and_trial(self):
        self.assertNotEqual(lr.sampler_name("campaign-1", 1), lr.sampler_name("campaign-2", 1))
        self.assertNotEqual(lr.sampler_name("campaign-2", 1), lr.sampler_name("campaign-2", 2))


class TrialStatusTest(unittest.TestCase):
    PASS = {"status": "EX02_PASS"}

    def test_full_evidence_is_diagnostic_pass(self):
        self.assertEqual(lr.trial_status(0, True, self.PASS), "DIAGNOSTIC_PASS")

    def test_missing_ex02_is_invalid_even_when_sampled(self):
        self.assertEqual(lr.trial_status(0, True, {"status": "EX02_FAIL"}), "INVALID_EVIDENCE")

    def test_uncovered_sampling_is_invalid(self):
        self.assertEqual(lr.trial_status(0, False, self.PASS), "INVALID_EVIDENCE")

    def test_k6_failure_is_recorded_as_failed(self):
        self.assertEqual(lr.trial_status(1, True, self.PASS), "FAILED_RECORDED")


class WarmupGateTest(unittest.TestCase):
    def test_clean_warmup_passes(self):
        lr.require_warmup_success(0)

    def test_failed_warmup_aborts_before_the_measured_window(self):
        with self.assertRaisesRegex(ValueError, "warm-up did not complete"):
            lr.require_warmup_success(1)
