"""Diagnostic-only harness for the first exploratory trial (issue 69)."""
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "diagnostics" / "first_trial")]

import analyze
import dataset
import diag_trial
import exploratory_trial
import fixture_scan
import sample_host
import server_log

BASE = ROOT / "workloads" / "point-read.js"
MERGED_ARGV = ["/bin/k6", "run", "--new-machine-readable-summary=false", "--quiet", str(BASE)]


class K6CommandTests(unittest.TestCase):
    def test_rewrite_runs_wrapper_with_requested_preallocation_and_raw_samples(self):
        argv = diag_trial.k6_argv(MERGED_ARGV, BASE, 100, Path("/o"))
        self.assertEqual(argv[-1], str(diag_trial.WRAPPER))
        self.assertIn(f"DIAG_BASE_SCRIPT={BASE}", argv)
        self.assertIn("DIAG_PREALLOCATED_VUS=100", argv)
        self.assertIn("json=/o/k6-samples.json.gz", argv)

    def test_rewrite_refuses_anything_but_the_merged_invocation(self):
        for argv in (MERGED_ARGV + ["--vus", "5"], MERGED_ARGV[:-1] + ["/elsewhere/point-read.js"]):
            with self.assertRaises(ValueError):
                diag_trial.k6_argv(argv, BASE, 10, Path("/o"))

    def test_only_the_two_authorised_preallocations_are_accepted(self):
        with self.assertRaises(ValueError):
            diag_trial.k6_argv(MERGED_ARGV, BASE, 50, Path("/o"))

    def test_scope_is_checked_on_the_parsed_arguments(self):
        def parsed(**change):
            return types.SimpleNamespace(**{"platform": "ruxbase", "mode": "read", "rate": 100, **change})
        diag_trial.check_scope(parsed())
        for change in ({"rate": 250}, {"mode": "mixed"}, {"platform": "supabase"}):
            with self.assertRaises(ValueError):
                diag_trial.check_scope(parsed(**change))

    def test_workload_rewrites_only_inside_the_call_and_restores(self):
        seen = []
        real = types.SimpleNamespace(run=lambda argv, **kw: seen.append(argv), DEVNULL=-3,
                                     TimeoutExpired=subprocess.TimeoutExpired,
                                     SubprocessError=subprocess.SubprocessError)

        def merged_run(*args, **kwargs):
            bench.subprocess.run(MERGED_ARGV)
            raise OSError("boom")

        bench = types.SimpleNamespace(ROOT=ROOT, subprocess=real, run=merged_run)
        with self.assertRaises(OSError):
            diag_trial.workload_fn(bench, 10)(output="/o")
        self.assertIs(bench.subprocess, real)
        self.assertEqual(seen[0][-1], str(diag_trial.WRAPPER))


class MainWiringTests(unittest.TestCase):
    def test_main_goes_through_the_merged_entry_point_and_relabels(self):
        seen = {}

        def merged_run(args, out, workload_fn=None):
            seen.update(rate=args.rate, injected=callable(workload_fn))
            Path(out).mkdir()
            (Path(out) / "exploratory-receipt.json").write_text(
                json.dumps({"kind": "EXPLORATORY_TRIAL", "status": "FAILED_RECORDED"}))

        files = ("local", "peer", "sut", "generator", "target-receipt", "probe-receipt", "historical-sut",
                 "historical-generator", "key-file", "dataset", "envelope", "resource-before",
                 "fixture-verification-pre", "trial-id")
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "run"
            argv = ["--checkout", str(ROOT), "--preallocated-vus", "100", "--purpose", "trial",
                    "--platform", "ruxbase", "--mode", "read", "--rate", "100", "--port", "18090",
                    "--clock-offset-ms", "0", "--clock-uncertainty-ms", "20", "--out", str(out)]
            argv += [token for name in files for token in ("--" + name, "x")]
            with mock.patch.object(exploratory_trial, "run", merged_run), mock.patch.object(sys, "argv", ["x"]), \
                    redirect_stdout(io.StringIO()):
                code = diag_trial.main(argv)
                self.assertIs(exploratory_trial.run, merged_run)
            written = json.loads((out / "exploratory-receipt.json").read_text())
        self.assertEqual((code, seen), (2, {"rate": 100, "injected": True}))
        self.assertEqual(written["kind"], diag_trial.KIND)


class ReceiptTests(unittest.TestCase):
    def test_relabelled_receipt_keeps_the_original_and_cannot_be_reconciled(self):
        journal = {"kind": "EXPLORATORY_TRIAL", "status": "WORKLOAD_OBSERVED_REVIEW_REQUIRED",
                   "ranked_ready": False, "trial_id": "a" * 32, "workload_sha256": "b" * 64,
                   "binding": {"x": 1}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "exploratory-receipt.json"
            path.write_text(json.dumps(journal))
            marked = diag_trial.relabel(Path(folder), 100, "trial")
            self.assertEqual(json.loads((Path(folder) / "exploratory-receipt.as-run.json").read_text()), journal)
            self.assertEqual(marked["kind"], diag_trial.KIND)
            self.assertFalse(marked["diagnostic"]["replaces_first_exploratory_trial"])
            self.assertEqual(marked["diagnostic"]["preallocated_vus"], 100)
            self.assertIn("diag_trial.py", marked["diagnostic"]["harness_sha256"])
            with self.assertRaisesRegex(ValueError, "exploratory journal"):
                exploratory_trial.reconcile(marked, {}, {}, {}, "unused")


class FixtureScanTests(unittest.TestCase):
    def test_authorization_probe_never_writes_and_is_accepted(self):
        calls = []
        rows = iter([{"id": "own"}, {"id": "other"}])

        def denied(client, method, path, token, body=None):
            calls.append(method)

        def ok(client, method, path, token, body=None):
            calls.append(method)
            return {"id": path.rsplit("/", 1)[-1]}

        seed = types.SimpleNamespace(
            auth=lambda *a: "token", ok=ok, denied=denied, NAMES={"users": "bench_users"},
            dataset=dataset, path_for=lambda table: "/api/" + table, expected_rows=lambda t, m: rows,
            same_row=lambda got, want: got["id"] == want["id"], require=lambda c, m: self.assertTrue(c, m))
        users = {dataset.record_id("u", n): "pw" for n in (0, 2)}
        result = fixture_scan.read_only_authorization(seed, None, {}, users)
        self.assertEqual(set(calls), {"GET"})
        self.assertTrue(exploratory_trial._authorization_evidence(result))


class AnalysisTests(unittest.TestCase):
    START = 1_000_000

    def point(self, metric, at, value, **tags):
        return {"metric": metric, "ms": self.START + at, "value": value, "tags": tags}

    def test_per_second_counts_offered_completed_dropped_and_vus(self):
        points = [self.point("diag_iteration_start_ms", 10, self.START + 10, vu="1"),
                  self.point("diag_iteration_start_ms", 1010, self.START + 1010, vu="2"),
                  self.point("iterations", 30, 1), self.point("iterations", 1030, 1),
                  self.point("dropped_iterations", 1500, 1),
                  self.point("http_req_duration", 30, 20.0, i="0"),
                  self.point("http_req_duration", 25, 5.0),
                  self.point("vus_max", 900, 10), self.point("vus_max", 1900, 11)]
        first, second = analyze.per_second(points, self.START, 2)
        self.assertEqual((first["offered"], first["completed"], first["dropped"]), (1, 1, 0))
        self.assertEqual((second["offered"], second["completed"], second["dropped"]), (2, 1, 1))
        self.assertEqual(first["duration_max_ms"], 20.0)
        self.assertEqual((first["initialized_vus"], second["initialized_vus"]), (10, 11))

    def test_offers_on_a_boundary_stay_in_the_second_they_end(self):
        points = [self.point("diag_iteration_start_ms", at, self.START + at, vu="1") for at in (10, 1000, 2000)]
        points.append(self.point("iterations", 2004, 1))
        first, second = analyze.per_second(points, self.START, 2)
        self.assertEqual((first["offered"], second["offered"], second["completed"]), (2, 1, 1))

    def test_join_splits_client_wait_into_server_time_and_the_rest(self):
        points = [self.point("diag_iteration_start_ms", 100, self.START + 100, vu="1"),
                  self.point("http_req_waiting", 190, 80.0, i="0"),
                  self.point("http_req_duration", 190, 90.0, i="0")]
        points[0]["tags"]["i"] = "0"
        server = [{"end_ms": self.START - 5000, "status": 200, "exec_ms": 1.0, "path": "/r/a"},
                  {"end_ms": self.START + 170, "status": 200, "exec_ms": 60.0, "path": "/r/a"},
                  {"end_ms": self.START + 175, "status": 404, "exec_ms": 2.0, "path": "/r/a"}]
        joined = analyze.join(points, server, ["/r/a"])
        self.assertEqual(joined, [{"i": 0, "start_ms": self.START + 100, "duration_ms": 90.0,
                                   "waiting_ms": 80.0, "server_ms": 60.0, "outside_server_ms": 20.0}])

    def test_ping_lines_become_round_trip_samples(self):
        text = "[1797418935.100000] 64 bytes from 10.0.0.1: icmp_seq=1 ttl=64 time=1.50 ms\n--- stats ---\n"
        self.assertEqual(analyze.parse_ping(text), [(1797418935100, 1.5)])

    def test_nearest_rank_percentile(self):
        self.assertEqual(analyze.percentile(list(range(1, 101)), 95), 95)
        self.assertIsNone(analyze.percentile([], 95))


class SamplerTests(unittest.TestCase):
    def test_proc_parsers(self):
        self.assertEqual(sample_host.cpu_ticks("cpu  10 0 5 80 1 0 0 4 0 0\ncpu0 1 1\n"),
                         {"total": 100, "idle": 80, "iowait": 1, "steal": 4})
        self.assertEqual(sample_host.pressure("some avg10=0.00 total=7\nfull avg10=0.00 total=3\n"),
                         {"some_us": 7, "full_us": 3})
        self.assertEqual(sample_host.flat("usage_usec 5\nnr_throttled 2\n"), {"usage_usec": 5, "nr_throttled": 2})


class ServerLogTests(unittest.TestCase):
    def test_log_row_keeps_only_timing_status_and_path(self):
        row = {"created": "2026-12-16 11:02:15.197Z",
               "data": {"status": 200, "execTime": 9.0, "url": "/r/a", "userIP": "10.0.0.2"}}
        self.assertEqual(server_log.slim(row),
                         {"end_ms": 1797418935197, "status": 200, "exec_ms": 9.0, "path": "/r/a"})


if __name__ == "__main__":
    unittest.main()
