"""Gate functions and durable campaign state of the role-reversal diagnostic."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "diagnostics" / "role_reversal")]

import exploratory_trial as x
import fixture_scan
import link_admission as link
import read_bench
import remote_resources as rr
import reversal_admission as a
import reversal_capture as c
import reversal_gate as g
import reversal_trial as tr
import test_exploratory_resources as xr
import test_exploratory_trial as t
import test_role_reversal as base

FIELDS = ["1F37EDB6", "ntp.example.invalid", "3", "1797400000.0", "0.000191", "0.000010",
          "0.000020", "1.2", "0.001", "0.01", "0.011979", "0.000908", "64.2", "Normal"]


def tracking(exit_line="exit=0", **change):
    fields = list(FIELDS)
    for index, value in change.items():
        fields[int(index[1:])] = value
    return ",".join(fields) + "\n" + exit_line + "\n"


class HostCaptureGateTests(unittest.TestCase):
    NOW = 10_000

    def check(self, sut=None, generator=None, exits=(2, 0), nonce=base.NONCE, commit=base.COMMIT):
        sut = base.host_row("sut", self.NOW) if sut is None else sut
        generator = base.host_row("generator", self.NOW) if generator is None else generator
        return a.check_captures(sut, generator, *exits, nonce, commit, now=self.NOW)

    def test_the_official_refusal_is_admitted_for_the_diagnostic_only(self):
        record = self.check()
        self.assertEqual(record["official_admission"]["result"], "REFUSED")
        self.assertIs(record["ranked_ready"], False)

    def test_only_the_expected_pair_of_exit_codes_is_accepted(self):
        for exits in ((0, 0), (1, 0), (3, 0), (130, 0), (255, 0), (2, 2), (2, 1), (2, 255)):
            with self.subTest(exits=exits), self.assertRaises(ValueError):
                self.check(exits=exits)

    def test_exit_2_never_admits_anything_by_itself(self):
        for name, row in (("no receipt", {}), ("not a mapping", []),
                          ("incomplete", {"schema": 1, "kind": "HOST_PREFLIGHT", "status": "INCOMPLETE"}),
                          ("no refusal", base.host_row("sut", self.NOW, effective_cpus=8,
                                                       memory_bytes=24 * base.GIB)),
                          ("further issue", base.host_row("sut", self.NOW, available_bytes_min=0))):
            with self.subTest(name), self.assertRaises(ValueError):
                self.check(sut=row)

    def test_the_receipts_must_belong_to_this_session_and_revision(self):
        for change in ({"nonce": "cd" * 16}, {"commit": "8" * 40}):
            with self.subTest(**change), self.assertRaises(ValueError):
                self.check(**change)


class ClockEvidenceTests(unittest.TestCase):
    def test_bound_is_offset_plus_dispersion_plus_half_delay(self):
        self.assertAlmostEqual(g.clock_bound_ms(tracking()), 7.0885, places=3)
        self.assertAlmostEqual(g.clock_bound_ms(tracking(f4="-0.000191")), 7.0885, places=3)

    def test_missing_malformed_unsuccessful_or_unsynchronised_output_is_refused(self):
        good = tracking()
        for name, text in (("nothing", ""), ("only the exit line", "exit=0\n"),
                           ("no exit status", good.replace("exit=0\n", "")),
                           ("command failed", tracking("exit=1")), ("command missing", "exit=127\n"),
                           ("daemon error", "506 Cannot talk to daemon\nexit=1\n"),
                           ("too few fields", "Reference ID,x\nexit=0\n"),
                           ("unsynchronised", tracking(f13="Not synchronised")),
                           ("stratum zero", tracking(f2="0")), ("no reference", tracking(f0="00000000")),
                           ("local reference", tracking(f0="7F7F0101")),
                           ("empty offset", tracking(f4="")), ("text offset", tracking(f4="x")),
                           ("nan dispersion", tracking(f11="nan")), ("infinite delay", tracking(f10="inf")),
                           ("negative delay", tracking(f10="-0.01"))):
            with self.subTest(name), self.assertRaises(ValueError):
                g.clock_bound_ms(text)

    def test_the_two_hosts_together_must_stay_within_the_declared_bound(self):
        self.assertLess(g.check_clocks(tracking(), tracking())["total_ms"], 20)
        with self.assertRaises(ValueError):
            g.check_clocks(tracking(), tracking(f4="0.007000"))


class CampaignStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Path(directory.name) / "ledger"

    def pass_run(self, cycle, purpose):
        a.claim_slot(self.ledger, cycle, purpose)
        a.clear_slot(self.ledger, cycle, purpose, "a" * 64)

    def refused(self, call, *args):
        with self.assertRaises(ValueError):
            call(self.ledger, *args)

    def test_a_trial_needs_a_cleared_warmup(self):
        a.claim_slot(self.ledger, "a", "warmup")
        self.refused(a.claim_slot, "a", "trial")

    def test_an_interrupted_or_incomplete_cycle_a_blocks_cycle_b(self):
        self.pass_run("a", "warmup")
        self.pass_run("a", "trial")
        self.refused(a.claim_slot, "b", "warmup")
        self.refused(a.check_campaign, "b")

    def test_completed_cycle_a_admits_cycle_b(self):
        self.pass_run("a", "warmup")
        self.pass_run("a", "trial")
        a.complete_cycle(self.ledger, "a")
        a.check_campaign(self.ledger, "b")
        self.pass_run("b", "warmup")

    def test_a_cycle_cannot_be_completed_without_both_cleared_runs(self):
        self.pass_run("a", "warmup")
        a.claim_slot(self.ledger, "a", "trial")
        self.refused(a.complete_cycle, "a")
        self.refused(a.clear_slot, "b", "warmup", "a" * 64)

    def test_a_recorded_stop_blocks_every_later_run_and_keeps_its_first_reason(self):
        self.pass_run("a", "warmup")
        a.stop_campaign(self.ledger, "first")
        a.stop_campaign(self.ledger, "second")
        self.refused(a.claim_slot, "a", "trial")
        self.refused(a.check_campaign, "a")
        self.assertEqual((self.ledger / "STOPPED").read_text().splitlines()[0], "first")


class CaptureEvidenceTests(unittest.TestCase):
    def test_memory_events_are_kept_when_sampling_fails(self):
        xr.FakeSampler.instances, xr.FakeSampler.fail_on_stop = [], True
        self.addCleanup(setattr, xr.FakeSampler, "fail_on_stop", False)
        with tempfile.TemporaryDirectory() as d:
            root = base.world(d)
            xr.write_json(root / "effective.json", base.compose([base.PRIVATE_PORT]))
            args = SimpleNamespace(**base.evidence_args(root), local=base.SUT_IP, peer=base.GEN_IP,
                                   api_port=base.PORT, platform="ruxbase", project="rbbench-abcdef012345",
                                   original="original.json", effective=str(root / "effective.json"))
            evidence = {}
            with patch.object(a, "current_identity", return_value=base.identity("sut")), \
                    patch.object(a, "live_sut"), patch.object(link, "route"), \
                    patch.object(c, "memory_events", return_value={"oom": 0, "oom_kill": 1}), \
                    patch.object(rr, "CAPTURE_SECONDS", 1), xr.enter_all(*xr.snapshot_patches()), \
                    self.assertRaises(ValueError):
                c.capture(args, evidence)
        self.assertEqual(evidence["memory_events"]["after"], {"oom": 0, "oom_kill": 1})


class FixtureReceiptTests(unittest.TestCase):
    def test_every_fixture_receipt_says_it_is_diagnostic_only(self):
        manifest = t.medium_manifest()

        def verify_table(client, table, manifest_, admin, evidence):
            evidence[table] = dict(manifest["tables"][table])

        seed = SimpleNamespace(
            Client=lambda *_: None, auth=lambda *_: "token", verify_table=verify_table,
            http=SimpleNamespace(client=SimpleNamespace(HTTPConnection=None)))
        dataset = SimpleNamespace(verify=lambda _: manifest, TABLES=tuple(manifest["tables"]))
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "admin.env").write_text("BENCH_ADMIN_EMAIL=a\nBENCH_ADMIN_PASSWORD=b\n")
            (root / "users.json").write_text("{}")
            with patch.dict(sys.modules, {"seed_ruxbase": seed, "dataset": dataset}), \
                    patch.object(fixture_scan, "read_only_authorization", return_value={}), \
                    patch("sys.stdout"):
                fixture_scan.main(["pre", "--checkout", str(ROOT), "--dataset", d, "--admin-env",
                                   str(root / "admin.env"), "--users", str(root / "users.json"),
                                   "--api-host", base.SUT_IP, "--project", "rbbench-abcdef012345",
                                   "--trial-id", base.TRIAL, "--out-dir", d])
            receipt = json.loads((root / f"pre-{base.TRIAL}.json").read_text())
        self.assertEqual(receipt["classification"], "ROLE_REVERSAL_DIAGNOSTIC_ONLY")
        self.assertIs(receipt["ranked_ready"], False)


# Stands in for k6 and sends nothing: it only writes what point-read.js would.
FAKE_K6 = """#!{python}
import gzip, json, os, sys
with gzip.open(next(v[5:] for v in sys.argv if v.startswith("json=")), "wt") as handle:
    handle.write("")
dropped, invalid = {dropped}, {invalid}
valid = 1000 - dropped - invalid
failures = dict.fromkeys({keys}, 0)
failures["http_5xx"] = invalid
json.dump({{"arrival_scheduler": "finite_flat_v1", "scenario_start_ms": {start}, "valid": valid,
           "invalid": invalid, "dropped": dropped, "within_slo": valid, "iterations": valid + invalid,
           "failure_counts": failures, "private_post_checks": 3,
           "latency_ms": {{"count": valid, "p(50)": 1.0, "p(95)": 2.0, "p(99)": 3.0}}}},
          open(os.environ["BENCH_SUMMARY_PATH"], "w"))
sys.exit(99 if dropped or invalid else 0)
"""


class RealWorkloadReceiptTests(unittest.TestCase):
    """The gate against what reversal_trial and read_bench really write, without k6 or a server."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = base.world(directory.name)
        self.manifest = t.write_trial_files(self.root)
        for patcher in (patch.object(a, "current_identity", return_value=base.identity("generator")),
                        patch.object(link, "route"), patch.object(x, "load_fixture", return_value=self.manifest),
                        patch.object(read_bench.dataset, "verify", return_value=t.medium_manifest()),
                        patch.dict(os.environ, {"BENCH_USER_TOKEN": "test-token",
                                                "PATH": f"{self.root}:{os.environ['PATH']}"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_real(self, dropped=0, invalid=0):
        k6 = self.root / "k6"
        k6.write_text(FAKE_K6.format(python=sys.executable, dropped=dropped, invalid=invalid,
                                     keys=read_bench.FAILURE_KEYS, start=t.WINDOW_START))
        k6.chmod(0o700)
        xr.write_json(self.root / "verification-pre.json", t.valid_fixture_verification_pre(self.manifest))
        args = SimpleNamespace(**base.evidence_args(self.root), local=base.GEN_IP, peer=base.SUT_IP,
                               port=base.PORT, platform="ruxbase", mode="read", rate=100, cycle="a",
                               purpose="warmup", dataset="d", envelope=str(self.root / "env.json"),
                               resource_before=str(self.root / "before.json"),
                               fixture_verification_pre=str(self.root / "verification-pre.json"),
                               ledger=str(self.root / "ledger"), clock_offset_ms=0, clock_uncertainty_ms=10,
                               confirm_clock_bound=True, allow_mutations=False, hosted=False)
        capture = t.valid_resource_capture()
        session = a.resource_session(a.bind_session(args, "generator"), base.TRIAL, base.SUT_IP,
                                     base.GEN_IP, base.PORT)
        capture["before"]["session"] = session
        xr.write_json(self.root / "before.json", capture["before"])
        journal = tr.run(args, self.root / "run")
        return journal, lambda: g.check_workload(self.root, "a", "warmup")

    def test_a_clean_run_passes_the_gate(self):
        journal, check = self.run_real()
        self.assertEqual(journal["status"], tr.OBSERVED, journal)
        self.assertEqual(check()[2]["status"], "DIAGNOSTIC_PASS")

    def test_dropped_offers_are_a_result_and_pass_the_gate(self):
        journal, check = self.run_real(dropped=14)
        self.assertEqual((journal["status"], journal["workload_status"]), (tr.FAILED, "FAIL"), journal)
        self.assertEqual(check()[2]["counts"]["dropped"], 14)

    def test_invalid_responses_do_not_pass_the_gate(self):
        journal, check = self.run_real(invalid=2)
        self.assertEqual(journal["status"], tr.FAILED, journal)
        with self.assertRaisesRegex(ValueError, "invalid responses"):
            check()


if __name__ == "__main__":
    unittest.main()
