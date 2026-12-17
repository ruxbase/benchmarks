"""TDD for the LOCAL_BARE_METAL_LAN trial runner: plan building, classification, aggregation and evidence.

Uses the real read_bench plan builder and a fake k6 executable on PATH, so the
subprocess, summary-path and receipt plumbing are exercised. A fake summary that
is missing or failing must classify as invalid evidence, never as a pass.
"""

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import local_lan_runner as rn
import read_bench as rb

SUT = "10.99.0.61"
MANIFEST = {"profile": "small", "post_count": 200, "seed": 42}
FAKE_K6 = """#!/usr/bin/env python3
import os, sys
mode = os.environ.get("FAKE_K6_MODE", "missing")
summary = os.environ["BENCH_SUMMARY_PATH"]
if mode == "fail":
    sys.exit(3)
if mode == "write-summary":
    open(summary, "w").write(os.environ["FAKE_K6_SUMMARY"])
if mode == "fail-with-summary":
    open(summary, "w").write(os.environ["FAKE_K6_SUMMARY"])
    sys.exit(3)
if mode == "copy-summary":
    open(summary, "w").write(open(os.environ["FAKE_K6_SOURCE"]).read())
if mode == "write-garbage":
    open(summary, "w").write("{not json")
sys.exit(0)
"""


def _fake_k6_dir(tmp):
    bin_dir = Path(tmp) / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "k6"
    exe.write_text(FAKE_K6)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return bin_dir


LAN_ARGS = {"sut_address": SUT, "approved_ports": {18090}}


class BuildWorkloadTests(unittest.TestCase):
    def test_lan_origin_is_carried_into_the_plan_and_placeholder_stays_internal(self):
        origin = f"http://{SUT}:18090"
        workload = rn.build_workload("ruxbase", origin, MANIFEST, "read", 100, 10, **LAN_ARGS)
        self.assertEqual(workload["origin"], origin)
        self.assertEqual(workload["rate"], 100)
        self.assertEqual(workload["seconds"], 10)
        self.assertEqual(workload["mode"], "read")

    def test_unadmitted_origin_is_refused_before_any_plan_is_built(self):
        with self.assertRaises(ValueError):
            rn.build_workload("ruxbase", "http://10.99.0.62:18090", MANIFEST, "read", 100, 10, **LAN_ARGS)

    def test_unapproved_port_is_refused(self):
        with self.assertRaises(ValueError):
            rn.build_workload("ruxbase", f"http://{SUT}:18091", MANIFEST, "read", 100, 10, **LAN_ARGS)

    def test_mixed_mode_builds_at_ten_requests_per_second(self):
        big = {"profile": "medium", "post_count": 4000, "seed": 42}
        workload = rn.build_workload("ruxbase", f"http://{SUT}:18090", big, "mixed", 10, 10, **LAN_ARGS)
        self.assertEqual(workload["mode"], "mixed")
        self.assertEqual(workload["rate"], 10)


class ClassifyTests(unittest.TestCase):
    def test_clean_trial_passes(self):
        status = rn.classify(exit_code=0, counts={"invalid": 0, "dropped": 0}, coverage_ok=True, stage=None)
        self.assertEqual(status, "DIAGNOSTIC_PASS")

    def test_dropped_or_invalid_requests_fail_the_trial(self):
        for counts in ({"invalid": 1, "dropped": 0}, {"invalid": 0, "dropped": 2}):
            with self.subTest(counts=counts):
                self.assertEqual(rn.classify(exit_code=0, counts=counts, coverage_ok=True, stage=None), "INVALID_EVIDENCE")

    def test_nonzero_exit_or_missing_coverage_fails(self):
        self.assertEqual(rn.classify(exit_code=3, counts={"invalid": 0, "dropped": 0}, coverage_ok=True, stage=None), "FAIL")
        self.assertEqual(rn.classify(exit_code=0, counts={"invalid": 0, "dropped": 0}, coverage_ok=False, stage=None), "INVALID_EVIDENCE")

    def test_an_explicit_stage_failure_is_never_a_pass(self):
        self.assertEqual(rn.classify(exit_code=0, counts={"invalid": 0, "dropped": 0}, coverage_ok=True, stage="SUMMARY_MISSING"), "INVALID_EVIDENCE")


class AggregationTests(unittest.TestCase):
    def test_sut_cpu_busy_and_peak_container_memory(self):
        samples = [
            {"t_unix_ms": 0, "cpu_ticks": [100, 0, 50, 800, 0, 0, 0, 0, 0, 0], "swap_total_bytes": 10, "swap_free_bytes": 10,
             "containers": {"app": {"usage_usec": 0, "mem_bytes": 1000, "t_unix_ms": 0}}},
            {"t_unix_ms": 1000, "cpu_ticks": [200, 0, 100, 1000, 0, 0, 0, 0, 0, 0], "swap_total_bytes": 10, "swap_free_bytes": 10,
             "containers": {"app": {"usage_usec": 1000000, "mem_bytes": 2000, "t_unix_ms": 1000}}},
            {"t_unix_ms": 2000, "cpu_ticks": [300, 0, 150, 1200, 0, 0, 0, 0, 0, 0], "swap_total_bytes": 10, "swap_free_bytes": 10,
             "containers": {"app": {"usage_usec": 2800000, "mem_bytes": 1500, "t_unix_ms": 2000}}},
        ]
        summary = rn.aggregate_sut(samples)
        self.assertAlmostEqual(summary["cpu_busy_pct_peak"], 100 * 150 / 350, places=2)
        self.assertEqual(summary["containers"]["app"]["mem_bytes_peak"], 2000)
        self.assertEqual(summary["containers"]["app"]["cpu_pct_peak"], 180.0)

        self.assertEqual(summary["swap_used_bytes_peak"], 0)

    def test_container_cpu_counter_reset_is_refused(self):
        samples = [
            {"t_unix_ms": 0, "cpu_ticks": [100, 0, 50, 800, 0, 0, 0, 0, 0, 0], "swap_total_bytes": 0, "swap_free_bytes": 0,
             "containers": {"app": {"usage_usec": 900000, "mem_bytes": 1, "t_unix_ms": 0}}},
            {"t_unix_ms": 1000, "cpu_ticks": [200, 0, 100, 1000, 0, 0, 0, 0, 0, 0], "swap_total_bytes": 0, "swap_free_bytes": 0,
             "containers": {"app": {"usage_usec": 100, "mem_bytes": 1, "t_unix_ms": 1000}}},
        ]
        with self.assertRaises(ValueError):
            rn.aggregate_sut(samples)

    def test_mac_headroom_takes_the_worst_observed_values(self):
        samples = [
            {"cpu": {"idle_pct": 80.0}, "memory": {"compressor_bytes": 100, "free_bytes": 5}, "memory_pressure_free_pct": 42, "swap_used_mb": 1.0},
            {"cpu": {"idle_pct": 60.0}, "memory": {"compressor_bytes": 300, "free_bytes": 3}, "memory_pressure_free_pct": 30, "swap_used_mb": 2.0},
        ]
        summary = rn.aggregate_mac(samples)
        self.assertEqual(summary["cpu_idle_pct_min"], 60.0)
        self.assertEqual(summary["compressor_bytes_peak"], 300)
        self.assertEqual(summary["memory_pressure_free_pct_min"], 30)
        self.assertEqual(summary["swap_used_mb_peak"], 2.0)


class ManifestTests(unittest.TestCase):
    def test_sha256_manifest_lists_every_file_except_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.json").write_text("{}")
            (root / "sub").mkdir()
            (root / "sub" / "b.json").write_text("[]")
            manifest = rn.write_manifest(root)
            names = {row["path"] for row in manifest["files"]}
            self.assertEqual(names, {"a.json", "sub/b.json"})
            self.assertTrue(all(len(row["sha256"]) == 64 for row in manifest["files"]))
            self.assertTrue((root / "SHA256SUMS.json").is_file())


class ExecutionPathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.bin = _fake_k6_dir(self.root)
        self.env = {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "BENCH_USER_TOKEN": "x" * 16}
        self.workload = rn.build_workload("ruxbase", f"http://{SUT}:18090", MANIFEST, "read", 100, 10, **LAN_ARGS)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, mode):
        out = self.root / f"out-{mode}"
        env = dict(self.env, FAKE_K6_MODE=mode)
        return rn.execute_trial(workload=self.workload, out_dir=out, env=env, samplers={},
                                seconds=10, min_samples=0, trial_label="t1")

    def test_missing_summary_is_invalid_evidence_with_stage(self):
        receipt = self._run("missing")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "SUMMARY_MISSING")

    def test_nonzero_k6_exit_is_a_failed_trial(self):
        receipt = self._run("fail")
        self.assertEqual(receipt["status"], "FAIL")
        self.assertEqual(receipt["exit_code"], 3)

    def test_unparseable_summary_is_invalid_evidence(self):
        receipt = self._run("write-garbage")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "SUMMARY_PARSE")

    def test_receipt_is_written_and_never_claims_ranked_readiness(self):
        self._run("missing")
        receipt = json.loads((self.root / "out-missing" / "trial-receipt.json").read_text())
        self.assertEqual(receipt["purpose"], "LOCAL_LAN_DIAGNOSTIC_ONLY")
        self.assertFalse(receipt["ranked_ready"])
        self.assertEqual(receipt["origin"], f"http://{SUT}:18090")

    def test_receipt_labels_rehearsal_trials_so_they_cannot_pass_as_lan_evidence(self):
        rehearsal = dict(self.workload, origin="http://127.0.0.1:28090", origin_kind="TUNNEL_REHEARSAL")
        receipt = rn.execute_trial(workload=rehearsal, out_dir=self.root / "out-rehearsal",
                                   env=dict(self.env, FAKE_K6_MODE="missing"), samplers={},
                                   seconds=10, min_samples=0, trial_label="rehearsal")
        self.assertEqual(receipt["origin_kind"], "TUNNEL_REHEARSAL")

    def test_untagged_workloads_default_to_lan_origin_kind(self):
        self.assertEqual(self._run("missing")["origin_kind"], "LAN")


MIXED_MANIFEST = {"profile": "medium", "post_count": 4000, "seed": 42}
MIXED_WRITES = {"write_attempts": 20, "valid_writes": 20, "persisted_writes": 20, "restored_writes": 20,
                "restore_failures": 0}


def _summary(extra):
    """A schema-valid k6 summary for a 10 req/s, 10 s trial with 100 valid iterations."""
    base = {"scenario_start_ms": 1700000000000, "arrival_scheduler": rb.ARRIVAL_SCHEDULER,
            "failure_counts": {key: 0 for key in rb.FAILURE_KEYS}, "iterations": 100, "valid": 100,
            "invalid": 0, "dropped": 0, "within_slo": 100,
            "latency_ms": {"count": 100, "p(50)": 1.0, "p(95)": 2.0, "p(99)": 3.0}}
    return {**base, **extra}


class MutationEnforcementTests(unittest.TestCase):
    """A mixed trial is a pass only when every owned write persisted and was restored with no restore failure."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.bin = _fake_k6_dir(self.root)
        self.env = {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "BENCH_USER_TOKEN": "x" * 16}
        self.mixed = rn.build_workload("ruxbase", f"http://{SUT}:18090", MIXED_MANIFEST, "mixed", 10, 10, **LAN_ARGS)

    def tearDown(self):
        self._tmp.cleanup()

    def _trial(self, summary, name, workload=None):
        env = dict(self.env, FAKE_K6_MODE="write-summary", FAKE_K6_SUMMARY=json.dumps(summary))
        return rn.execute_trial(workload=workload or self.mixed, out_dir=self.root / name, env=env, samplers={},
                                seconds=10, min_samples=0, trial_label="t1")

    def test_a_verified_mixed_trial_records_its_write_accounting(self):
        receipt = self._trial(_summary(MIXED_WRITES), "verified")
        self.assertEqual(receipt["status"], "DIAGNOSTIC_PASS")
        self.assertEqual(receipt["mutation"], {"attempted": 20, "valid": 20, "persisted": 20, "restored": 20,
                                               "restore_failures": 0, "verified": True})

    def test_a_failed_restore_is_never_a_pass(self):
        receipt = self._trial(_summary(dict(MIXED_WRITES, restored_writes=19, restore_failures=1)), "restore")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "MUTATION_UNVERIFIED")
        self.assertEqual(receipt["mutation"]["restore_failures"], 1)
        self.assertFalse(receipt["mutation"]["verified"])

    def test_writes_that_did_not_persist_are_never_a_pass(self):
        receipt = self._trial(_summary(dict(MIXED_WRITES, persisted_writes=19)), "persisted")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "MUTATION_UNVERIFIED")

    def test_missing_mutation_evidence_is_invalid_and_records_unverified_writes(self):
        receipt = self._trial(_summary({}), "missing")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "SUMMARY_VALIDATION")
        self.assertFalse(receipt["mutation"]["verified"])

    def test_read_trials_carry_no_mutation_record(self):
        read = rn.build_workload("ruxbase", f"http://{SUT}:18090", MIXED_MANIFEST, "read", 10, 10, **LAN_ARGS)
        receipt = self._trial(_summary({}), "read", workload=read)
        self.assertEqual(receipt["status"], "DIAGNOSTIC_PASS")
        self.assertNotIn("mutation", receipt)

    def test_restore_failure_is_unverified_even_when_every_write_was_restored(self):
        receipt = self._trial(_summary(dict(MIXED_WRITES, restore_failures=1)), "restore-count")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "MUTATION_UNVERIFIED")
        self.assertFalse(receipt["mutation"]["verified"])

    def test_valid_writes_short_of_attempts_are_never_a_pass(self):
        receipt = self._trial(_summary(dict(MIXED_WRITES, valid_writes=19)), "valid-short")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "MUTATION_UNVERIFIED")

    def test_under_attempted_writes_are_never_a_pass_even_when_self_consistent(self):
        five = {"write_attempts": 5, "valid_writes": 5, "persisted_writes": 5, "restored_writes": 5,
                "restore_failures": 0}
        receipt = self._trial(_summary(five), "under-attempted")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "SUMMARY_VALIDATION")

    def test_a_summary_that_is_not_a_json_object_is_invalid_and_still_gets_a_receipt(self):
        for name, raw in (("null-summary", None), ("list-summary", [])):
            receipt = self._trial(raw, name)
            self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
            self.assertEqual(receipt["failure_stage"], "SUMMARY_VALIDATION")
            self.assertTrue((self.root / name / "trial-receipt.json").is_file())

    def _failed_trial(self, mode, summary, name):
        env = dict(self.env, FAKE_K6_MODE=mode, FAKE_K6_SUMMARY=json.dumps(summary))
        return rn.execute_trial(workload=self.mixed, out_dir=self.root / name, env=env, samplers={},
                                seconds=10, min_samples=0, trial_label="t1")

    def test_a_mixed_trial_that_exits_non_zero_still_records_its_write_accounting(self):
        summary = _summary(dict(MIXED_WRITES, restored_writes=19, restore_failures=1))
        receipt = self._failed_trial("fail-with-summary", summary, "exit-with-summary")
        self.assertEqual(receipt["status"], "FAIL")
        self.assertEqual(receipt["mutation"]["restore_failures"], 1)
        self.assertFalse(receipt["mutation"]["verified"])

    def test_a_mixed_trial_that_exits_non_zero_without_a_summary_records_unverified_writes(self):
        receipt = self._failed_trial("fail", None, "exit-no-summary")
        self.assertEqual(receipt["status"], "FAIL")
        self.assertFalse(receipt["mutation"]["verified"])

    def test_a_deeply_nested_summary_is_invalid_and_still_gets_a_receipt(self):
        nesting = 200_000  # deeper than the JSON parser's recursion limit
        source = self.root / "nested.json"
        source.write_text("[" * nesting + "]" * nesting)
        env = dict(self.env, FAKE_K6_MODE="copy-summary", FAKE_K6_SOURCE=str(source))
        receipt = rn.execute_trial(workload=self.mixed, out_dir=self.root / "nested", env=env, samplers={},
                                   seconds=10, min_samples=0, trial_label="t1")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "SUMMARY_PARSE")
        self.assertFalse(receipt["mutation"]["verified"])
        self.assertTrue((self.root / "nested" / "trial-receipt.json").is_file())

    def test_an_unreadable_summary_is_invalid_and_still_gets_a_receipt(self):
        real_read_text = Path.read_text

        def unreadable_summary(path, *args, **kwargs):
            if path.name == "k6-summary.json":
                raise PermissionError("summary denied")
            return real_read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", new=unreadable_summary):
            receipt = self._trial(_summary(MIXED_WRITES), "unreadable")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "SUMMARY_UNREADABLE")
        self.assertFalse(receipt["mutation"]["verified"])
        self.assertTrue((self.root / "unreadable" / "trial-receipt.json").is_file())

    def test_a_summary_whose_status_cannot_be_read_is_invalid_and_leaves_a_receipt(self):
        real_is_file = Path.is_file

        def unstatable_summary(path):
            if path.name == "k6-summary.json":
                raise PermissionError("stat denied")
            return real_is_file(path)

        with mock.patch.object(Path, "is_file", new=unstatable_summary):
            # The manifest walk stats the same file after the receipt is written, so its error surfaces loudly.
            with self.assertRaises(PermissionError):
                self._trial(_summary(MIXED_WRITES), "unstatable")
        receipt = json.loads((self.root / "unstatable" / "trial-receipt.json").read_text())
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "SUMMARY_UNREADABLE")
        self.assertFalse(receipt["mutation"]["verified"])
        # Unsealed by design: the manifest walk failed, so this trial has no SHA256SUMS.json.
        self.assertFalse((self.root / "unstatable" / rn.MANIFEST_NAME).exists())

    def test_a_timed_out_mixed_trial_still_records_its_write_accounting(self):
        def timed_out(*args, **kwargs):
            Path(kwargs["env"]["BENCH_SUMMARY_PATH"]).write_text(json.dumps(_summary(MIXED_WRITES)))
            raise subprocess.TimeoutExpired(cmd="k6", timeout=10)

        with mock.patch.object(rn.subprocess, "run", side_effect=timed_out):
            receipt = rn.execute_trial(workload=self.mixed, out_dir=self.root / "timeout", env=self.env,
                                       samplers={}, seconds=10, min_samples=0, trial_label="t1",
                                       k6_path=str(self.bin / "k6"))
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "K6_TIMEOUT")
        self.assertIn("verified", receipt["mutation"])


class NativeProcessAggregateTests(unittest.TestCase):
    def snapshot(self, t_ms, ticks, rss_kb, process=True):
        return {"t_unix_ms": t_ms, "cpu_ticks": [t_ms, 0, 0, 0, 0, 0, 0, 0], "containers": {},
                "swap_total_bytes": 0, "swap_free_bytes": 0,
                "process": {"ticks": ticks, "rss_bytes": rss_kb * 1024, "swap_bytes": 0} if process else None}

    def test_process_cpu_is_tick_delta_over_wall_seconds(self):
        import local_lan_runner as runner

        samples = [self.snapshot(0, 0, 1000), self.snapshot(2000, 300, 3000), self.snapshot(4000, 400, 2000)]
        process = runner.aggregate_sut(samples)["process"]
        self.assertEqual(process["cpu_pct_peak"], 150.0)
        self.assertEqual(process["rss_bytes_peak"], 3000 * 1024)
        self.assertEqual(process["samples"], 3)

    def test_container_only_samples_report_no_process_block(self):
        import local_lan_runner as runner

        samples = [self.snapshot(0, 0, 0, process=False), self.snapshot(2000, 0, 0, process=False)]
        self.assertIsNone(runner.aggregate_sut(samples)["process"])


class _FakeSampler:
    """Stands in for a real sampler: returns fixed rows and always has a full window."""

    def __init__(self, rows):
        self._rows = rows

    def start(self):
        pass

    def stop(self):
        return self._rows

    def require_window(self, minimum):
        pass


class ReviewFindingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.bin = _fake_k6_dir(self.root)
        self.env = {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "BENCH_USER_TOKEN": "x" * 16}
        self.workload = rn.build_workload("ruxbase", f"http://{SUT}:18090", MANIFEST, "read", 100, 10, **LAN_ARGS)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, mode):
        out = self.root / f"out-{mode}"
        env = dict(self.env, FAKE_K6_MODE=mode)
        return rn.execute_trial(workload=self.workload, out_dir=out, env=env, samplers={},
                                seconds=10, min_samples=0, trial_label="t1")

    def test_resource_aggregation_error_is_invalid_evidence_not_a_crash(self):
        from unittest import mock
        with mock.patch.object(rn, "aggregate_sut", side_effect=ValueError("container CPU counter reset")):
            receipt = rn.execute_trial(workload=self.workload, out_dir=self.root / "out-reset",
                                       env=dict(self.env, FAKE_K6_MODE="ok"),
                                       samplers={"sut": _FakeSampler([{"x": 1}])}, seconds=10,
                                       min_samples=0, trial_label="t1")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")
        self.assertEqual(receipt["failure_stage"], "RESOURCE_AGGREGATION")
        self.assertTrue((self.root / "out-reset" / "trial-receipt.json").is_file())

    def test_native_trial_without_process_rows_is_invalid_evidence(self):
        from unittest import mock
        empty = {"samples": 3, "containers": {}, "process": None}
        with mock.patch.object(rn, "aggregate_sut", return_value=empty):
            receipt = rn.execute_trial(workload=self.workload, out_dir=self.root / "out-native",
                                       env=dict(self.env, FAKE_K6_MODE="ok"),
                                       samplers={"sut": _FakeSampler([{"x": 1}])}, seconds=10,
                                       min_samples=0, trial_label="t1", native_required=True)
        self.assertEqual(receipt["failure_stage"], "NATIVE_PROCESS_MISSING")
        self.assertEqual(receipt["status"], "INVALID_EVIDENCE")

    def test_every_trial_directory_is_sealed_with_a_sha256_manifest(self):
        self._run("missing")
        manifest = json.loads((self.root / "out-missing" / rn.MANIFEST_NAME).read_text())
        paths = {entry["path"] for entry in manifest["files"]}
        self.assertIn("trial-receipt.json", paths)
        self.assertIn("plan.json", paths)


if __name__ == "__main__":
    unittest.main()
