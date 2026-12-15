import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import exploratory_trial as e
import link_admission as link
import remote_transport as t


def args(**over):
    base = dict(
        local="10.0.0.2", peer="10.0.0.1", port=18090, sut="s", generator="g",
        target_receipt="t", probe_receipt="p", key_file="k", dataset="d",
        trial_id="a" * 32, platform="ruxbase", mode="read", rate=100,
        envelope="env.json", network_observation="net.jsonl",
        clock_offset_ms=0, clock_uncertainty_ms=10, confirm_clock_bound=True,
        confirm_disposable=True, confirm_exploratory=True,
        confirm_exclusive_workload=True, confirm_trusted_private_network=True,
        allow_mutations=False, hosted=False,
    )
    base.update(over)
    return SimpleNamespace(**base)


def session():
    return {"execution": "OPERATOR_PRIVATE_LINK", "host_pair_verified": True,
            "source_commit": "a" * 40, "source_tree": "b" * 40,
            "host_receipt_sha256": {"sut": "c" * 64, "generator": "d" * 64},
            "nonce": "12" * 16}


def failed_link_receipts():
    target = {"kind": "PRIVATE_LINK_GENERATOR_DIAGNOSTIC", "mode": "serve",
              "status": "INCOMPLETE", "ranked_ready": False,
              "link_session_fingerprint": "e" * 64}
    probe = {"kind": "PRIVATE_LINK_GENERATOR_DIAGNOSTIC", "mode": "probe",
             "status": "INCOMPLETE", "ranked_ready": False,
             "link_session_fingerprint": "f" * 64}
    return target, probe


class ExploratoryTrialTests(unittest.TestCase):
    def test_workload_contract_rates_and_modes(self):
        for rate in (100, 250, 500):
            e.check_exploratory_workload("read", rate, 10, 1, platform="ruxbase")
            e.check_exploratory_workload("query", rate, 10, 1, platform="appwrite")
        for bad in (("read", 10, 10, 1), ("read", 1000, 10, 1), ("read", 100, 20, 1),
                    ("read", 100, 10, 2), ("auth", 100, 10, 1), ("read", True, 10, 1)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                e.check_exploratory_workload(*bad, platform="ruxbase")

    def test_mixed_equivalence_exclusions_preserved(self):
        for platform in ("ruxbase", "supabase", "trailbase"):
            e.check_exploratory_workload("mixed", 100, 10, 1, platform=platform, allow_mutations=True)
        with self.assertRaises(ValueError):  # Appwrite B02 is NOT_EQUIVALENT
            e.check_exploratory_workload("mixed", 100, 10, 1, platform="appwrite", allow_mutations=True)
        with self.assertRaises(ValueError):  # mutation needs explicit opt-in
            e.check_exploratory_workload("mixed", 100, 10, 1, platform="ruxbase", allow_mutations=False)
        self.assertEqual(e.cohort_for("trailbase", "mixed"), "empty_ack_plus_readback")
        self.assertEqual(e.cohort_for("ruxbase", "mixed"), "full_record_update")

    def test_explicit_authorization_required(self):
        e.scope(args())
        for flag in ("confirm_disposable", "confirm_exploratory",
                     "confirm_exclusive_workload", "confirm_trusted_private_network",
                     "confirm_clock_bound"):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                e.scope(args(**{flag: False}))
        for offset, bound in ((1001, 10), (0, 0), (0, 101), (0, True), (True, 10)):
            with self.subTest(offset=offset, bound=bound), self.assertRaises(ValueError):
                e.scope(args(clock_offset_ms=offset, clock_uncertainty_ms=bound))
        with self.assertRaises(ValueError):
            e.scope(args(trial_id="xyz"))

    def test_envelope_is_exact_and_fixture_scope_enforced(self):
        good = {"schema": 1, "platform": "ruxbase", "cpu": 5,
                "memory_bytes": 6442450944, "swap_bytes": 0}
        self.assertEqual(e.validate_envelope(good, "ruxbase")["cpu"], 5)
        for bad in (dict(good, cpu=4), dict(good, memory_bytes=1), dict(good, swap_bytes=1),
                    dict(good, platform="supabase"), {k: v for k, v in good.items() if k != "cpu"}):
            with self.assertRaises(ValueError):
                e.validate_envelope(bad, "ruxbase")
        manifest = {"profile": "medium", "seed": 42}
        with self.assertRaises(ValueError):  # full fixture scope reuses fixture_admission.scope
            e.validate_fixture_manifest(manifest)

    def test_network_observation_mandatory_and_parseable(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "net.jsonl"
            p.write_text("")
            with self.assertRaises(ValueError):
                e.validate_network_observation(p)
            p.write_text('{"t": 1.0, "cpu": {}}\n{"t": 2.0, "cpu": {}}\n')
            info = e.validate_network_observation(p)
            self.assertEqual(info["lines"], 2)
            self.assertEqual(info["sha256"], hashlib.sha256(p.read_bytes()).hexdigest())
            p.write_text("not-json\n")
            with self.assertRaises(ValueError):
                e.validate_network_observation(p)

    def test_failed_link_evidence_recorded_never_as_pass(self):
        target, probe = failed_link_receipts()
        rec = e.assess_link_evidence(target, probe)
        self.assertEqual(rec["recorded_status"], "FAILED_RECORDED_NOT_A_PASS")
        self.assertEqual(rec["target"]["status"], "INCOMPLETE")
        self.assertFalse(rec["ranked_ready"])
        ok_target = dict(target, status="PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED")
        ok_probe = dict(probe, status="PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED")
        rec2 = e.assess_link_evidence(ok_target, ok_probe)
        self.assertEqual(rec2["recorded_status"], "PASSED_RECORDED_NOT_CLAIMED")
        self.assertFalse(rec2["ranked_ready"])  # exploratory never matures into ranked

    def test_exploratory_admission_binds_host_and_records_link_without_reconcile(self):
        a = args()
        target, probe = failed_link_receipts()
        admission = e.ExploratoryAdmission(a)
        self.assertIsInstance(admission, t.Admission)
        with patch.object(link, "bind_session", return_value=session()) as bind, \
             patch.object(link, "route") as route, \
             patch.object(link, "receipt", side_effect=lambda path: (target, "e" * 64) if path == "t" else (probe, "f" * 64)), \
             patch.object(link, "secret", return_value="ab" * 32), \
             patch.object(link, "reconcile", side_effect=AssertionError("competitive reconcile must not be called")):
            binding = admission.validate(admission.origin)
            bind.assert_called_once()
            route.assert_called_once_with(a.local, a.peer, False)
        self.assertFalse(binding["ranked_ready"])
        self.assertEqual(binding["competitive_admission"], "NOT_ESTABLISHED_EXPLORATORY")
        self.assertEqual(binding["competitive_link_evidence"]["recorded_status"], "FAILED_RECORDED_NOT_A_PASS")
        self.assertEqual(binding["kind"], "EXPLORATORY_REMOTE_TRANSPORT_DIAGNOSTIC")
        self.assertNotIn("10.0.0.1", json.dumps(binding).replace("10.0.0.2", ""))

    def test_exploratory_admission_requires_host_pair(self):
        admission = e.ExploratoryAdmission(args())
        with patch.object(link, "bind_session", side_effect=ValueError("stale host evidence")):
            with self.assertRaises(ValueError):
                admission.validate(admission.origin)

    def test_private_only_endpoints(self):
        for over in (dict(peer="8.8.8.8"), dict(peer="127.0.0.1"), dict(local="10.0.0.1", peer="10.0.0.1"),
                     dict(port=80), dict(port=True)):
            with self.subTest(over=over), self.assertRaises(ValueError):
                e.ExploratoryAdmission(args(**over))

    def test_missing_link_evidence_refuses(self):
        admission = e.ExploratoryAdmission(args())
        target, probe = failed_link_receipts()
        def receipt(path):
            if path == "p":
                raise ValueError("missing probe receipt")
            return target, "e" * 64
        with patch.object(link, "bind_session", return_value=session()), \
             patch.object(link, "route"), patch.object(link, "receipt", side_effect=receipt), \
             patch.object(link, "secret", return_value="ab" * 32):
            with self.assertRaises(ValueError):
                admission.validate(admission.origin)

    def test_competitive_admission_still_rejects_failed_link(self):
        # Real competitive reconcile must still refuse the incomplete receipts.
        sess = dict(session(), execution="OPERATOR_PRIVATE_LINK")
        common = {**sess, "kind": "PRIVATE_LINK_GENERATOR_DIAGNOSTIC", "ranked_ready": False,
                  "profile_sha256": link.profile_hash(), "link_session_fingerprint": "d" * 64}
        samples = [{"busy_pct": 20, "steal_pct": 0, "iowait_pct": 0,
                    "available_bytes": 3 * 1024 ** 3} for _ in range(10)]
        target = {**common, "mode": "serve", "status": "PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED",
                  "started_unix": 1000, "ended_unix": 1150,
                  "target": {"kind": "SYNTHETIC_LINK_TARGET", "ranked_ready": False, "hosted": False,
                             "accepted": 61020, "total": 61020, "denied": 0}}
        generator = {**common, "mode": "probe", "status": "INCOMPLETE",
                     "started_unix": 1005, "ended_unix": 1040, "probe_ms": [1.0] * 20,
                     "probe_p95_ms": 1.0, "stages": []}
        with self.assertRaises(ValueError):
            link.reconcile(target, generator, sess, now=1151)
        a = args()
        samples_ok = samples
        generator_ok = {**generator, "status": "PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED",
                        "stages": [{"rate": r, "status": "DIAGNOSTIC_PASS", "exit_code": 0,
                                    "headroom_status": "OBSERVED_REVIEW_REQUIRED", "samples": samples_ok,
                                    "elapsed_seconds": 10.2, "summary_sha256": "e" * 64,
                                    "measurement": {"valid": r * 10, "invalid": 0, "dropped": 0,
                                                    "p50_ms": 1, "p95_ms": 2, "p99_ms": 3}}
                                   for r in (100, 1000, 5000)]}
        self.assertEqual(link.reconcile(target, generator_ok, sess, now=1151)["status"],
                         "PRIVATE_LINK_PAIR_REVIEW_REQUIRED")
        self.assertFalse(a.confirm_exploratory is False)  # exploratory flags do not weaken competitive args

    def test_workload_receipt_validation_visible_failures(self):
        binding = {"kind": "EXPLORATORY_REMOTE_TRANSPORT_DIAGNOSTIC"}
        good = {"kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "DIAGNOSTIC_PASS",
                "ranked_ready": False, "platform": "ruxbase", "mode": "read",
                "rate": 100, "seconds": 10, "repeat": 1,
                "remote_transport": binding, "trials": [{"private_route_rechecked": True}]}
        e.validate_workload_receipt(good, "ruxbase", "read", 100, binding)
        for bad in (dict(good, status="FAIL"), dict(good, ranked_ready=True),
                    dict(good, rate=10), dict(good, remote_transport={}),
                    dict(good, trials=[{"private_route_rechecked": False}])):
            with self.assertRaises(ValueError):
                e.validate_workload_receipt(bad, "ruxbase", "read", 100, binding)

    def test_run_success_is_exploratory_observed_never_ranked(self):
        import read_bench as r
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "env.json").write_text(json.dumps(
                {"schema": 1, "platform": "ruxbase", "cpu": 5,
                 "memory_bytes": 6442450944, "swap_bytes": 0}))
            (root / "net.jsonl").write_text('{"t": 1.0, "cpu": {}}\n')
            a = args(envelope=str(root / "env.json"), network_observation=str(root / "net.jsonl"))
            target, probe = failed_link_receipts()
            manifest = {"seed": 42}
            def fake_run(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed,
                         mode="read", output=None, remote_admission=None, **kw):
                self.assertIsInstance(remote_admission, e.ExploratoryAdmission)
                binding = remote_admission.validate(origin)
                out = Path(output); out.mkdir(mode=0o700, parents=True, exist_ok=True)
                receipt = {"kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "DIAGNOSTIC_PASS",
                           "ranked_ready": False, "platform": platform, "mode": mode,
                           "rate": rate, "seconds": seconds, "repeat": repeat,
                           "remote_transport": binding,
                           "trials": [{"private_route_rechecked": True}]}
                (out / "receipt.json").write_text(json.dumps(receipt))
                return 0
            with patch.object(link, "bind_session", return_value=session()), \
                 patch.object(link, "route"), \
                 patch.object(link, "receipt", side_effect=lambda path: (target, "e" * 64) if path == "t" else (probe, "f" * 64)), \
                 patch.object(link, "secret", return_value="ab" * 32), \
                 patch.object(e, "load_fixture", return_value=manifest), \
                 patch.object(r, "run", side_effect=fake_run):
                result = e.run(a, root / "trial")
            self.assertEqual(result["status"], "EXPLORATORY_OBSERVED_REVIEW_REQUIRED")
            self.assertIs(result["ranked_ready"], False)
            self.assertEqual(result["competitive_admission"], "NOT_ESTABLISHED_EXPLORATORY")
            self.assertEqual(result["actual_competitive_workloads"], 0)
            self.assertEqual(result["competitive_link_evidence"]["recorded_status"],
                             "FAILED_RECORDED_NOT_A_PASS")

    def test_run_failure_remains_visible(self):
        import read_bench as r
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "env.json").write_text(json.dumps(
                {"schema": 1, "platform": "ruxbase", "cpu": 5,
                 "memory_bytes": 6442450944, "swap_bytes": 0}))
            (root / "net.jsonl").write_text('{"t": 1.0, "cpu": {}}\n')
            a = args(envelope=str(root / "env.json"), network_observation=str(root / "net.jsonl"))
            target, probe = failed_link_receipts()
            def fake_run(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed,
                         mode="read", output=None, remote_admission=None, **kw):
                binding = remote_admission.validate(origin)
                out = Path(output); out.mkdir(mode=0o700, parents=True, exist_ok=True)
                (out / "receipt.json").write_text(json.dumps(
                    {"kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "FAIL",
                     "ranked_ready": False, "platform": platform, "mode": mode,
                     "rate": rate, "seconds": seconds, "repeat": repeat,
                     "remote_transport": binding, "trials": []}))
                return 1
            with patch.object(link, "bind_session", return_value=session()), \
                 patch.object(link, "route"), \
                 patch.object(link, "receipt", side_effect=lambda path: (target, "e" * 64) if path == "t" else (probe, "f" * 64)), \
                 patch.object(link, "secret", return_value="ab" * 32), \
                 patch.object(e, "load_fixture", return_value={"seed": 42}), \
                 patch.object(r, "run", side_effect=fake_run):
                result = e.run(a, root / "trial")
            self.assertNotEqual(result["status"], "EXPLORATORY_OBSERVED_REVIEW_REQUIRED")
            self.assertFalse(result["ranked_ready"])


if __name__ == "__main__":
    unittest.main()
