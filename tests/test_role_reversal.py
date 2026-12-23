"""Role-reversal diagnostic (owner-authorised, non-ranked): admission, scope, capture and trial.

The two hosts swap roles: the original Generator is the SUT and the original SUT
is the Generator. Historical fixtures keep their original roles.
"""
import contextlib
import copy
import io
import json
import os
import re
import shlex
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "diagnostics" / "role_reversal")]

import analyze
import exploratory_trial as x
import host_admission as h
import link_admission as link
import read_bench
import remote_resources as rr
import reversal_admission as a
import reversal_capture as c
import reversal_trial as tr
import test_exploratory_resources as xr
import test_exploratory_trial as t
import vps_envelope as v

GIB = 1024 ** 3
NONCE, COMMIT, TREE = "ab" * 16, "7" * 40, "6" * 40
TRIAL = "a" * 32
SUT_IP, GEN_IP, PORT = "10.0.0.2", "10.0.0.1", 18090
SUT_MACHINE = t.MACHINE_IDS["generator"]  # the original Generator is now the SUT
GEN_MACHINE = t.MACHINE_IDS["sut"]        # the original SUT is now the Generator
BOOT = {"sut": "7" * 32, "generator": "4" * 32}
SIX_CORE = {"effective_cpus": 6, "memory_bytes": 12541460480, "available_bytes_min": 11 * GIB}
BUSY = [{"busy_pct": 90.0, "steal_pct": 0.0, "iowait_pct": 0.0}] * 6


def host_row(role, now, **over):
    """A receipt as host_admission.collect would write it for the reversed host."""
    row = t.historical_host(role)
    machine = SUT_MACHINE if role == "sut" else GEN_MACHINE
    row.update(nonce=NONCE, source_commit=COMMIT, source_tree=TREE,
               machine_fingerprint=h.fingerprint("machine", NONCE, machine),
               boot_fingerprint=h.fingerprint("boot", NONCE, BOOT[role]),
               started_unix=now - 60, ended_unix=now - 30)
    if role == "sut":
        row.update(SIX_CORE)
    row.update(over)
    row["issues"] = h.issues(row)
    row["status"] = "BLOCKED" if row["issues"] else "HOST_PREFLIGHT_REVIEW_REQUIRED"
    return row


def identity(role, **over):
    machine = SUT_MACHINE if role == "sut" else GEN_MACHINE
    return {"machine_id": machine, "boot_id": BOOT[role], "commit": COMMIT, "tree": TREE,
            "clean": True, **over}


def world(root):
    """Preserved failed link evidence (original roles) plus fresh reversed host receipts."""
    root, now = Path(root), int(time.time())
    target, probe = t.failed_link_receipts()
    for name, value, indent in (("t", target, None), ("p", probe, None),
                                ("hs", t.historical_host("sut"), 2), ("hg", t.historical_host("generator"), 2),
                                ("sut", host_row("sut", now), 2), ("generator", host_row("generator", now), 2)):
        xr.write_json(root / f"{name}.json", value, indent=indent)
    return root


def evidence_args(root, **over):
    base = dict(trial_id=TRIAL, sut=str(root / "sut.json"), generator=str(root / "generator.json"),
                target_receipt=str(root / "t.json"), probe_receipt=str(root / "p.json"),
                historical_sut=str(root / "hs.json"), historical_generator=str(root / "hg.json"),
                confirm_disposable=True, confirm_role_reversal=True,
                confirm_exclusive_workload=True, confirm_trusted_private_network=True)
    base.update(over)
    return base


def compose(app_ports, pg_ports=None):
    return {"name": "rbbench-abcdef012345",
            "services": {"app": {"ports": app_ports}, "postgres": {"ports": pg_ports} if pg_ports else {}}}


PRIVATE_PORT = {"host_ip": SUT_IP, "published": str(PORT), "target": 8090}


class PairTests(unittest.TestCase):
    def pair(self, sut=None, generator=None, now=10_000):
        return a.diagnostic_pair(sut or host_row("sut", now), generator or host_row("generator", now), now=now)

    def test_six_core_sut_is_accepted_only_as_a_recorded_official_refusal(self):
        record = self.pair()
        self.assertEqual(record["official_admission"]["result"], "REFUSED")
        self.assertEqual(record["official_admission"]["sut_issues"], ["CPU_CAPACITY", "MEMORY_CAPACITY"])
        self.assertEqual(record["classification"], "ROLE_REVERSAL_DIAGNOSTIC_ONLY")
        self.assertIs(record["ranked_ready"], False)
        with self.assertRaises(ValueError):
            h.pair(host_row("sut", 10_000), host_row("generator", 10_000), now=10_000)

    def test_every_other_host_condition_stays_mandatory(self):
        bad_sut = ({"swap_bytes": 1}, {"docker_container_count": 1}, {"tracked_clean": False},
                   {"samples": BUSY}, {"available_bytes_min": 4 * GIB}, {"effective_cpus": 5})
        bad_generator = ({"effective_cpus": 2}, {"docker_container_count": 2},
                         {"tools": {"python": "3.12.3", "git": "2.48.0"}})
        for over in bad_sut:
            with self.subTest(sut=over), self.assertRaises(ValueError):
                self.pair(sut=host_row("sut", 10_000, **over))
        for over in bad_generator:
            with self.subTest(generator=over), self.assertRaises(ValueError):
                self.pair(generator=host_row("generator", 10_000, **over))

    def test_a_receipt_that_hides_its_issues_is_refused(self):
        forged = dict(host_row("sut", 10_000), issues=[], status="HOST_PREFLIGHT_REVIEW_REQUIRED")
        with self.assertRaises(ValueError):
            self.pair(sut=forged)

    def test_stale_mismatched_or_cloned_sessions_are_refused(self):
        sut, generator = host_row("sut", 10_000), host_row("generator", 10_000)
        for bad, now in ((dict(generator, nonce="0" * 32), 10_000),
                         (dict(generator, source_commit="f" * 40), 10_000),
                         (dict(generator, machine_fingerprint=sut["machine_fingerprint"]), 10_000),
                         (generator, 10_901)):
            with self.subTest(now=now), self.assertRaises(ValueError):
                a.diagnostic_pair(sut, bad, now=now)


class IdentityTests(unittest.TestCase):
    def test_each_host_must_hold_the_other_historical_role(self):
        hist_sut, hist_gen = t.historical_host("sut"), t.historical_host("generator")
        a.check_reversed_identity("sut", SUT_MACHINE, hist_sut, hist_gen)
        a.check_reversed_identity("generator", GEN_MACHINE, hist_sut, hist_gen)
        for role, machine in (("sut", GEN_MACHINE), ("generator", SUT_MACHINE), ("sut", "9" * 32)):
            with self.subTest(role=role, machine=machine), self.assertRaises(ValueError):
                a.check_reversed_identity(role, machine, hist_sut, hist_gen)


class ScopeTests(unittest.TestCase):
    def scope(self, **over):
        base = dict(platform="ruxbase", mode="read", rate=100, cycle="a", purpose="warmup")
        return a.check_scope(SimpleNamespace(**{**base, **over}))

    def test_preallocated_vus_follow_from_the_authorised_slot(self):
        self.assertEqual(self.scope(), 10)
        self.assertEqual(self.scope(purpose="trial"), 10)
        self.assertEqual(self.scope(cycle="b"), 10)
        self.assertEqual(self.scope(cycle="b", purpose="trial"), 100)

    def test_anything_outside_the_authorised_workload_is_refused(self):
        for change in ({"rate": 250}, {"rate": 500}, {"mode": "mixed"}, {"platform": "supabase"},
                       {"cycle": "c"}, {"purpose": "extra"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.scope(**change)

    def test_each_authorised_run_is_claimed_once_and_in_order(self):
        with tempfile.TemporaryDirectory() as d:
            for cycle, purpose in (("a", "trial"), ("b", "warmup")):
                with self.assertRaises(ValueError):
                    a.claim_slot(d, cycle, purpose)
            for cycle, purpose in (("a", "warmup"), ("a", "trial"), ("b", "warmup"), ("b", "trial")):
                a.claim_slot(d, cycle, purpose)
                with self.assertRaises(ValueError):
                    a.claim_slot(d, cycle, purpose)
                a.clear_slot(d, cycle, purpose, "a" * 64)
                if purpose == "trial":
                    a.complete_cycle(d, cycle)
            self.assertEqual(len([n for n in Path(d).iterdir() if "." not in n.name]), 4)


class ContainmentTests(unittest.TestCase):
    def test_api_is_published_on_the_private_address_only_and_postgres_not_at_all(self):
        a.check_containment(compose([PRIVATE_PORT]), SUT_IP, PORT)
        for model in (compose([dict(PRIVATE_PORT, host_ip="0.0.0.0")]),
                      compose([{"published": str(PORT), "target": 8090}]),
                      compose([PRIVATE_PORT, dict(PRIVATE_PORT, host_ip="203.0.113.5")]),
                      compose([]),
                      compose([PRIVATE_PORT], [{"published": "5432", "target": 5432}])):
            with self.subTest(model=model), self.assertRaises(ValueError):
                a.check_containment(model, SUT_IP, PORT)

    def test_live_sut_floor_keeps_swap_off_and_the_envelope_inside_the_host(self):
        a.check_live_resources(6, 12541460480, 0)
        for cpu, memory, swap in ((5, 12541460480, 0), (6, 6 * GIB, 0), (6, 12541460480, 1)):
            with self.subTest(cpu=cpu, memory=memory, swap=swap), self.assertRaises(ValueError):
                a.check_live_resources(cpu, memory, swap)


class BindingTests(unittest.TestCase):
    def test_binding_records_reversal_refusal_and_failed_link_evidence(self):
        for role in ("sut", "generator"):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as d, \
                    patch.object(a, "current_identity", return_value=identity(role)):
                binding = a.bind_session(SimpleNamespace(**evidence_args(world(d))), role)
            self.assertEqual(binding["classification"], "ROLE_REVERSAL_DIAGNOSTIC_ONLY")
            self.assertIs(binding["ranked_ready"], False)
            self.assertEqual(binding["link_evidence_status"], "FAILED_RECORDED_NOT_A_PASS")
            self.assertEqual(binding["official_admission"]["result"], "REFUSED")
            self.assertEqual(binding["competitive_admission"], "NOT_ESTABLISHED_ROLE_REVERSAL")

    def test_wrong_host_dirty_checkout_or_missing_confirmation_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            for over in ({"machine_id": GEN_MACHINE}, {"clean": False}, {"commit": "0" * 40},
                         {"boot_id": "0" * 32}):
                with self.subTest(over=over), patch.object(a, "current_identity", return_value=identity("sut", **over)), \
                        self.assertRaises(ValueError):
                    a.bind_session(SimpleNamespace(**evidence_args(root)), "sut")
            for flag in ("confirm_role_reversal", "confirm_exclusive_workload", "confirm_disposable",
                         "confirm_trusted_private_network"):
                with self.subTest(flag=flag), patch.object(a, "current_identity", return_value=identity("sut")), \
                        self.assertRaises(ValueError):
                    a.bind_session(SimpleNamespace(**evidence_args(root, **{flag: False})), "sut")


class CaptureTests(unittest.TestCase):
    def test_capture_binds_the_reversed_sut_in_the_shape_the_merged_validators_accept(self):
        xr.FakeSampler.instances, xr.FakeSampler.fail_on_stop = [], False
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            xr.write_json(root / "effective.json", compose([PRIVATE_PORT]))
            args = SimpleNamespace(**evidence_args(root), local=SUT_IP, peer=GEN_IP, api_port=PORT,
                                   platform="ruxbase", project="rbbench-abcdef012345",
                                   original="original.json", effective=str(root / "effective.json"))
            evidence, published = {}, []
            with patch.object(a, "current_identity", return_value=identity("sut")), \
                    patch.object(a, "live_sut"), patch.object(link, "route"), \
                    patch.object(c, "memory_events", return_value={"oom": 0, "oom_kill": 0}), \
                    patch.object(rr, "CAPTURE_SECONDS", 10), xr.enter_all(*xr.snapshot_patches()):
                c.capture(args, evidence, on_before=published.append)
        self.assertEqual(evidence["status"], "CAPTURED_REVIEW_REQUIRED")
        self.assertEqual(evidence["before"]["session"]["classification"], "ROLE_REVERSAL_DIAGNOSTIC_ONLY")
        self.assertEqual(published, [evidence["before"]])
        self.assertEqual(evidence["memory_events"]["after"], {"oom": 0, "oom_kill": 0})
        x.validate_resource_capture(evidence, "ruxbase", TRIAL)


class TrialTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = world(directory.name)
        self.manifest = t.write_trial_files(self.root)
        for patcher in (patch.object(a, "current_identity", return_value=identity("generator")),
                        patch.object(link, "route"), patch.object(x, "load_fixture", return_value=self.manifest),
                        patch.object(tr.shutil, "which", return_value="/bin/k6"),
                        patch.dict(os.environ, {"BENCH_USER_TOKEN": "test-token"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def args(self, **over):
        root = self.root
        pre = t.valid_fixture_verification_pre(self.manifest)
        xr.write_json(root / "verification-pre.json", pre)
        base = dict(evidence_args(root), local=GEN_IP, peer=SUT_IP, port=PORT, platform="ruxbase", mode="read",
                    rate=100, cycle="a", purpose="warmup", dataset="d",
                    envelope=str(root / "env.json"), resource_before=str(root / "before.json"),
                    fixture_verification_pre=str(root / "verification-pre.json"),
                    ledger=str(root / "ledger"), clock_offset_ms=0, clock_uncertainty_ms=10,
                    confirm_clock_bound=True, allow_mutations=False, hosted=False)
        base.update(over)
        return SimpleNamespace(**base)

    def capture_for(self, binding):
        capture = t.valid_resource_capture()
        session = a.resource_session(binding, TRIAL, SUT_IP, GEN_IP, PORT)
        for phase in ("before", "after"):
            capture[phase]["session"] = session
        return capture

    def run_trial(self, args, workload_rc=0):
        (self.root / "ledger").mkdir(exist_ok=True)
        xr.write_json(self.root / "before.json", self.capture_for(
            a.bind_session(args, "generator"))["before"])
        calls = []

        def workload(read_bench_module, preallocated):
            def run(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed, mode="read",
                    output=None, remote_admission=None, **kw):
                binding = remote_admission.validate(origin)
                calls.append((origin, rate, seconds, preallocated))
                out = Path(output)
                out.mkdir(mode=0o700, parents=True)
                xr.write_json(out / "receipt.json", {
                    "kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "DIAGNOSTIC_PASS" if not workload_rc else "FAIL",
                    "ranked_ready": False, "platform": platform, "mode": mode, "rate": rate, "seconds": seconds,
                    "repeat": repeat, "remote_transport": binding,
                    "trials": [{"private_route_rechecked": True, "measurement_window": t.WINDOW}]})
                return workload_rc
            return run
        with patch.object(tr, "vu_workload", side_effect=workload):
            return tr.run(args, self.root / f"run-{args.cycle}-{args.purpose}"), calls

    def test_run_is_labelled_diagnostic_unranked_and_bound_to_the_private_sut(self):
        receipt, calls = self.run_trial(self.args())
        self.assertEqual(calls, [(f"http://{SUT_IP}:{PORT}", 100, 10, 10)])
        self.assertEqual(receipt["kind"], "ROLE_REVERSAL_DIAGNOSTIC_TRIAL")
        self.assertEqual(receipt["classification"], "ROLE_REVERSAL_DIAGNOSTIC_ONLY")
        self.assertIs(receipt["ranked_ready"], False)
        self.assertEqual(receipt["actual_competitive_workloads"], 0)
        self.assertEqual(receipt["status"], "WORKLOAD_OBSERVED_REVIEW_REQUIRED")

    def test_missing_prerequisites_do_not_use_up_an_authorised_run(self):
        for name, patcher in (("k6", patch.object(tr.shutil, "which", return_value=None)),
                              ("token", patch.dict(os.environ, {"BENCH_USER_TOKEN": ""}))):
            with self.subTest(missing=name), patcher:
                receipt, calls = self.run_trial(self.args())
                self.assertEqual((receipt["status"], calls), ("FAILED_RECORDED", []))
                self.assertFalse((self.root / "ledger" / "0-a-warmup").exists())
                (self.root / "run-a-warmup" / "diagnostic-receipt.json").unlink()
                (self.root / "run-a-warmup").rmdir()

    def test_a_failed_workload_is_preserved_and_its_slot_stays_used(self):
        receipt, _ = self.run_trial(self.args(), workload_rc=1)
        self.assertEqual(receipt["status"], "FAILED_RECORDED")
        with self.assertRaises(ValueError):
            a.claim_slot(self.root / "ledger", "a", "warmup")

    def test_a_failed_run_keeps_its_status_while_its_post_evidence_is_still_checked(self):
        receipt, _ = self.run_trial(self.args(), workload_rc=1)
        row = json.loads((self.root / "run-a-warmup" / "workload" / "receipt.json").read_text())
        self.write_network()
        result = tr.reconcile(receipt, row, self.capture_for(receipt["binding"]),
                              t.valid_fixture_verification_post(self.manifest), self.root / "net.jsonl")
        self.assertEqual(result["status"], "FAILED_RECORDED")
        self.assertEqual(result["post_evidence"], "VALIDATED")

    def test_reconcile_cli_succeeds_on_validated_evidence_even_for_a_failed_run(self):
        receipt, _ = self.run_trial(self.args(), workload_rc=1)
        self.write_network()
        xr.write_json(self.root / "capture.json", self.capture_for(receipt["binding"]))
        xr.write_json(self.root / "post.json", t.valid_fixture_verification_post(self.manifest))
        argv = ["reconcile", "--trial-dir", str(self.root / "run-a-warmup"),
                "--resource-capture", str(self.root / "capture.json"),
                "--fixture-verification-post", str(self.root / "post.json"),
                "--network-observation", str(self.root / "net.jsonl"), "--out", str(self.root / "done.json")]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tr.main(argv), 0)
        self.assertEqual(json.loads((self.root / "done.json").read_text())["status"], "FAILED_RECORDED")

    def write_network(self):
        rows = copy.deepcopy(t.valid_network_rows())
        for net in rows:
            net["private_ip"] = SUT_IP if net["host"] == "sut" else GEN_IP
        (self.root / "net.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def test_reconcile_requires_the_same_session_and_complete_post_evidence(self):
        receipt, _ = self.run_trial(self.args())
        row = json.loads((self.root / "run-a-warmup" / "workload" / "receipt.json").read_text())
        capture = self.capture_for(receipt["binding"])
        post = t.valid_fixture_verification_post(self.manifest)
        self.write_network()
        result = tr.reconcile(receipt, row, capture, post, self.root / "net.jsonl")
        self.assertEqual(result["status"], "ROLE_REVERSAL_OBSERVED_REVIEW_REQUIRED")
        self.assertIs(result["ranked_ready"], False)
        other = copy.deepcopy(capture)
        for phase in ("before", "after"):
            other[phase]["session"]["trial_id"] = "b" * 32
        with self.assertRaises(ValueError):
            tr.reconcile(receipt, row, other, post, self.root / "net.jsonl")


class VuCommandTests(unittest.TestCase):
    BASE = ROOT / "workloads" / "point-read.js"
    MERGED = ["/bin/k6", "run", "--new-machine-readable-summary=false", "--quiet", str(BASE)]

    def test_rewrite_keeps_the_merged_script_and_sets_preallocation_and_raw_samples(self):
        argv = tr.k6_argv(self.MERGED, self.BASE, 100, Path("/o"))
        self.assertEqual(argv[-1], str(tr.WRAPPER))
        for expected in (f"DIAG_BASE_SCRIPT={self.BASE}", "DIAG_PREALLOCATED_VUS=100", "json=/o/k6-samples.json.gz"):
            self.assertIn(expected, argv)

    def test_rewrite_refuses_other_invocations_and_preallocations(self):
        for argv, vus in ((self.MERGED + ["--vus", "5"], 10), (self.MERGED, 50)):
            with self.subTest(vus=vus), self.assertRaises(ValueError):
                tr.k6_argv(argv, self.BASE, vus, Path("/o"))

    def test_workload_is_rewritten_only_inside_the_call(self):
        seen = []
        fake = SimpleNamespace(run=lambda argv, **kw: seen.append(argv), DEVNULL=-3,
                               TimeoutExpired=read_bench.subprocess.TimeoutExpired,
                               SubprocessError=read_bench.subprocess.SubprocessError)
        with patch.object(read_bench, "subprocess", fake):
            with patch.object(read_bench, "run",
                              side_effect=lambda *x_, **kw: read_bench.subprocess.run(self.MERGED)):
                tr.vu_workload(read_bench, 100)(output="/o")
            self.assertIs(read_bench.subprocess, fake)
        self.assertIn("DIAG_PREALLOCATED_VUS=100", seen[0])


class OperatorScriptTests(unittest.TestCase):
    """The cycle script's Python commands must be ones the parsers accept."""
    SCRIPT = (ROOT / "diagnostics" / "role_reversal" / "run_cycle.sh").read_text()

    def argv(self, marker):
        lines = [line for line in self.SCRIPT.splitlines() if marker in line]
        self.assertEqual(len(lines), 1, marker)
        return shlex.split(re.split(r';| > |"(?: |$)', lines[0].split(marker, 1)[1])[0])

    def test_capture_run_and_reconcile_commands_parse(self):
        capture = c.build_parser().parse_args(self.argv("reversal_capture.py "))
        self.assertTrue(capture.confirm_role_reversal)
        run = tr.build_parser().parse_args(["run", *self.argv("reversal_trial.py run ")])
        self.assertEqual((run.platform, run.mode, run.rate, run.port), ("ruxbase", "read", 100, 18090))
        self.assertTrue(run.confirm_clock_bound)
        done = tr.build_parser().parse_args(["reconcile", *self.argv("reversal_trial.py reconcile ")])
        self.assertEqual(done.out, "reconciled.json")

    def test_only_the_authorised_runs_are_started(self):
        calls = re.findall(r'^run_one (\w+) "\$\w" (\S+)$', self.SCRIPT, re.M)
        self.assertEqual(calls, [("warmup", "10"), ("trial", '"$VUS"')])
        self.assertIn('VUS=10; [[ $CYCLE == b ]] && VUS=100', self.SCRIPT)


class AnalysisTests(unittest.TestCase):
    def test_nearest_rank_percentile(self):
        self.assertEqual(analyze.percentile([5, 1, 3, 2, 4], 95), 5)
        self.assertIsNone(analyze.percentile([], 95))


if __name__ == "__main__":
    unittest.main()
