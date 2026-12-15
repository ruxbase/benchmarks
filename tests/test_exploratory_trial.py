import copy
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import exploratory_trial as e
import fixture_admission
import link_admission as link
import remote_transport as t
import vps_envelope as v

WINDOW_START = 1700000000000
WINDOW = {"kind": "k6_nominal_arrival_window", "start_unix_ms": WINDOW_START,
          "end_unix_ms": WINDOW_START + 10000}


def args(**over):
    base = dict(
        local="10.0.0.2", peer="10.0.0.1", port=18090, sut="s", generator="g",
        target_receipt="t", probe_receipt="p", key_file="k", dataset="d",
        trial_id="a" * 32, platform="ruxbase", mode="read", rate=100,
        envelope="env.json", network_observation="net.jsonl",
        resource_capture="capture.json", fixture_verification="verification.json",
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


def historical_session():
    return {"execution": "OPERATOR_PRIVATE_LINK", "host_pair_verified": True,
            "source_commit": "1" * 40, "source_tree": "2" * 40,
            "host_receipt_sha256": {"sut": "c" * 64, "generator": "d" * 64},
            "nonce": "34" * 16, "profile_sha256": link.profile_hash(),
            "link_session_fingerprint": "e" * 64}


def failed_link_receipts():
    common = historical_session()
    target = {**common, "kind": "PRIVATE_LINK_GENERATOR_DIAGNOSTIC", "mode": "serve",
              "status": "INCOMPLETE", "ranked_ready": False,
              "started_unix": 1000, "ended_unix": 1100}
    probe = {**common, "kind": "PRIVATE_LINK_GENERATOR_DIAGNOSTIC", "mode": "probe",
             "status": "INCOMPLETE", "ranked_ready": False,
             "started_unix": 1005, "ended_unix": 1040}
    return target, probe


def medium_manifest():
    tables = {name: {"rows": count, "sha256": str(i + 1) * 64}
              for i, (name, count) in enumerate(sorted(fixture_admission.COUNTS.items()))}
    return {"schema": 1, "profile": "medium", "seed": 42, "post_count": 100000,
            "tenants": 100, "format": "canonical-jsonl", "total_rows": 200700,
            "tables": tables}


RUXBASE_PROBES = {"ordinary_login": 2, "own_read": 2, "cross_tenant_read_denied": 2,
                  "anonymous_read_denied": 1, "tenant_lists_verified": 2,
                  "anonymous_list_empty": 1, "forbidden_updates_denied_and_verified": 2,
                  "own_update_persisted_and_restored": 1}


def valid_fixture_verification(manifest, **over):
    obj = {"platform": "ruxbase", "kind": "RUXBASE_MEDIUM_NATIVE_SEED",
           "status": "DIAGNOSTIC_PASS", "ranked_ready": False, "trial_id": "a" * 32,
           "project": "rbbench-abcdef012345", "fixture": copy.deepcopy(manifest),
           "native_fixture_content_verified": True,
           "persisted_before": copy.deepcopy(manifest["tables"]),
           "persisted_after": copy.deepcopy(manifest["tables"]),
           "verified_rows": {k: val["rows"] for k, val in manifest["tables"].items()},
           "probes": dict(RUXBASE_PROBES)}
    obj.update(over)
    return obj


def valid_snapshot():
    services = {name: {"pid": 100 + i, "container_id": str(i + 3) * 64}
                for i, name in enumerate(sorted(v.p.expected_services("ruxbase")))}
    return {"status": v.p.STATUS, "kind": "ACTUAL_DOCKER_SHARED_ENVELOPE",
            "platform": "ruxbase", "ranked_ready": False, "profile": v.budget(),
            "cpu_quota_cores": "5", "memory_max_bytes": 6442450944,
            "memory_swap_max_bytes": 0, "unassigned_processes": 0,
            "stable_snapshot": True, "service_count": len(services),
            "effective_cpu_count": 8,
            "no_stricter_cpu_memory_limits_observed": True,
            "process_count": 4, "services": services}


def valid_resource_capture(**over):
    snapshot = valid_snapshot()
    before = {"kind": "VPS_RESOURCE_OBSERVATION", "status": v.STATUS, "ranked_ready": False,
              "phase": "before", "platform": "ruxbase",
              "observed_unix": WINDOW_START // 1000 - 30,
              "session": session(), "snapshot": copy.deepcopy(snapshot),
              "runtime_binding": {"compose_delta": {"project": "rbbench-abcdef012345"}},
              "host_exclusivity": "NOT_ESTABLISHED"}
    after = copy.deepcopy(before)
    after.update(phase="after", observed_unix=WINDOW_START // 1000 + 40)
    samples = [{"wall_ms": WINDOW_START - 25000 + i * 1000,
                "monotonic_ns": i * 1000000000, "cpu_usage_usec": i * 1500000,
                "memory_bytes": 100000 + i, "swap_bytes": 0, "oom": 0, "oom_kill": 0}
               for i in range(60)]
    obj = {"kind": "REMOTE_SUT_CAPTURE", "status": "CAPTURED_REVIEW_REQUIRED",
           "ranked_ready": False, "error_class": None, "platform": "ruxbase",
           "trial_id": "a" * 32, "capture_seconds": 60,
           "before": before, "after": after, "samples": samples,
           "sampled_inventory": {"scope": "LOCAL_DOCKER_INVENTORY_ONLY",
                                  "checks": len(samples) + 1,
                                  "expected_container_count": len(snapshot["services"])},
           "exclusive_workload_confirmed": True}
    obj.update(over)
    return obj


def valid_network_rows(**over):
    rows = []
    for host, ip in (("sut", "10.0.0.1"), ("generator", "10.0.0.2")):
        for i in range(13):
            row = {"timestamp_ms": WINDOW_START - 1000 + i * 1000, "trial_id": "a" * 32,
                   "host": host, "interface": "eth1", "private_ip": ip}
            row.update(over)
            rows.append(row)
    rows.sort(key=lambda r: (r["timestamp_ms"], r["host"]))
    return rows


def write_trial_files(root):
    manifest = medium_manifest()
    (root / "env.json").write_text(json.dumps(
        {"schema": 1, "platform": "ruxbase", "cpu": 5,
         "memory_bytes": 6442450944, "swap_bytes": 0}))
    (root / "capture.json").write_text(json.dumps(valid_resource_capture()))
    (root / "verification.json").write_text(json.dumps(valid_fixture_verification(manifest)))
    (root / "net.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in valid_network_rows()))
    return manifest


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

    def test_network_observation_concurrent_and_bound(self):
        # EX-03: observations must cover the measured window for both hosts,
        # bound to trial/host/private interface; context only, never subtracted.
        def check(rows):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "net.jsonl"
                p.write_text("".join(json.dumps(r) + "\n" for r in rows))
                return e.validate_network_observation(p, "a" * 32, WINDOW, "10.0.0.2", "10.0.0.1")
        info = check(valid_network_rows())
        self.assertEqual(info["lines"], 26)
        self.assertIs(info["context_only"], True)
        self.assertIs(info["latency_subtracted"], False)
        self.assertEqual({h: info["hosts"][h]["lines"] for h in info["hosts"]},
                         {"sut": 13, "generator": 13})
        bad_sets = [
            [],  # empty
            [r for r in valid_network_rows() if r["host"] == "sut"],  # one host only
            [dict(r, timestamp_ms=r["timestamp_ms"] - 60000) for r in valid_network_rows()],  # stale
            [dict(r, timestamp_ms=r["timestamp_ms"] + 60000) for r in valid_network_rows()],  # after window
            valid_network_rows(trial_id="b" * 32),  # unrelated trial
            valid_network_rows(interface="lo"),  # loopback interface
            valid_network_rows(private_ip="8.8.8.8"),  # public endpoint
            [r for r in valid_network_rows() if not (WINDOW_START + 2000 <= r["timestamp_ms"] <= WINDOW_START + 8000)],  # mid gap
        ]
        for rows in bad_sets:
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                check(rows)
        swapped = valid_network_rows()
        for r in swapped:  # sut/generator IP swap
            r["private_ip"] = "10.0.0.2" if r["host"] == "sut" else "10.0.0.1"
        with self.assertRaises(ValueError):
            check(swapped)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "net.jsonl"
            p.write_text("not-json\n")
            with self.assertRaises(ValueError):
                e.validate_network_observation(p, "a" * 32, WINDOW, "10.0.0.2", "10.0.0.1")

    def test_resource_capture_requires_runtime_evidence(self):
        # EX-01: a manual envelope declaration alone must not suffice.
        good = valid_resource_capture()
        loaded, sha = e.validate_resource_capture(good, "ruxbase", "a" * 32)
        self.assertEqual(loaded["platform"], "ruxbase")
        self.assertEqual(len(sha), 64)
        bads = []
        b = copy.deepcopy(good); b["before"]["snapshot"]["cpu_quota_cores"] = "3"; bads.append(b)
        b = copy.deepcopy(good); b["after"]["snapshot"] = dict(b["after"]["snapshot"], memory_swap_max_bytes=1); bads.append(b)
        b = copy.deepcopy(good); b["after"]["snapshot"]["services"]["app"]["pid"] = 999; bads.append(b)
        b = copy.deepcopy(good); b["before"]["snapshot"]["unassigned_processes"] = 1; bads.append(b)
        bads.append(dict(good, platform="supabase"))
        bads.append(dict(good, trial_id="b" * 32))
        bads.append(dict(good, status="INCOMPLETE"))
        bads.append(dict(good, error_class="ValueError"))
        bads.append(dict(good, sampled_inventory=dict(good["sampled_inventory"], checks=3)))
        bads.append({"schema": 1, "platform": "ruxbase", "cpu": 5,
                     "memory_bytes": 6442450944, "swap_bytes": 0})  # declaration only
        for bad in bads:
            with self.assertRaises(ValueError):
                e.validate_resource_capture(bad, "ruxbase", "a" * 32)
        # Window alignment via the existing remote_resources.align reconciliation.
        result = e.validate_resource_alignment(good, WINDOW, 0, 10)
        self.assertGreaterEqual(result["covered_seconds"], 8)
        bad = copy.deepcopy(good)
        bad["samples"] = [dict(s, swap_bytes=1) for s in bad["samples"]]
        with self.assertRaises(ValueError):
            e.validate_resource_alignment(bad, WINDOW, 0, 10)
        bad = copy.deepcopy(good)
        bad["samples"] = bad["samples"][:10]
        with self.assertRaises(ValueError):
            e.validate_resource_alignment(bad, WINDOW, 0, 10)

    def test_fixture_verification_requires_persisted_evidence(self):
        # EX-02: canonical manifest alone is insufficient; native persisted
        # verification for all 200,700 records + authorization evidence required.
        manifest = medium_manifest()
        good = valid_fixture_verification(manifest)
        info = e.validate_fixture_verification(good, manifest, "ruxbase", "a" * 32)
        self.assertEqual(info["verified_rows"], 200700)
        self.assertEqual(info["deployment_identity"], "rbbench-abcdef012345")
        bads = []
        b = copy.deepcopy(good); b["native_fixture_content_verified"] = False; bads.append(b)
        b = copy.deepcopy(good); b["persisted_after"]["posts"]["sha256"] = "9" * 64; bads.append(b)
        b = copy.deepcopy(good); b["persisted_before"] = {}; bads.append(b)
        b = copy.deepcopy(good); b["verified_rows"]["posts"] = 99999; bads.append(b)
        b = copy.deepcopy(good); del b["verified_rows"]["users"]; bads.append(b)
        b = copy.deepcopy(good); b.pop("probes"); bads.append(b)  # no authorization evidence
        b = copy.deepcopy(good); b["probes"] = dict(RUXBASE_PROBES, cross_tenant_read_denied=0); bads.append(b)
        bads.append(dict(good, platform="supabase"))
        bads.append(dict(good, trial_id="b" * 32))
        b = copy.deepcopy(good); b.pop("project"); bads.append(b)  # no deployment identity
        b = copy.deepcopy(good); b["fixture"]["tables"]["posts"]["sha256"] = "9" * 64; bads.append(b)
        b = copy.deepcopy(good); b.pop("trial_id"); bads.append(b)
        for bad in bads:
            with self.assertRaises(ValueError):
                e.validate_fixture_verification(bad, manifest, "ruxbase", "a" * 32)
        # Counter-form authorization evidence (Appwrite/TrailBase seed shape) also passes.
        counter = copy.deepcopy(good); counter.pop("probes")
        counter.update(ordinary_logins=2, positive_reads=2, foreign_reads_denied=2,
                       anonymous_reads_denied=1)
        e.validate_fixture_verification(counter, manifest, "ruxbase", "a" * 32)

    def test_historical_link_evidence_binding(self):
        # EX-04: receipts from one preserved campaign on two distinct hosts;
        # fresh exploratory nonce/commit are NOT required to match.
        target, probe = failed_link_receipts()
        rec = e.assess_link_evidence(target, probe)
        self.assertEqual(rec["recorded_status"], "FAILED_RECORDED_NOT_A_PASS")
        self.assertEqual(rec["historical_session"]["nonce"], "34" * 16)
        self.assertEqual(rec["historical_session"]["host_receipt_sha256"],
                         {"sut": "c" * 64, "generator": "d" * 64})
        bads = []
        for mutate in (
            lambda r: r.update(link_session_fingerprint="f" * 64),
            lambda r: r.update(nonce="56" * 16),
            lambda r: r.update(source_commit="3" * 40),
            lambda r: r.update(profile_sha256="0" * 64),
            lambda r: r.update(host_receipt_sha256={"sut": "c" * 64, "generator": "9" * 64}),
            lambda r: r.update(host_receipt_sha256={"sut": "c" * 64, "generator": "c" * 64}),
            lambda r: r.pop("nonce"),
            lambda r: r.update(started_unix=2000, ended_unix=2100),
            lambda r: r.update(ended_unix=1000),
        ):
            t2, p2 = copy.deepcopy(target), copy.deepcopy(probe)
            mutate(p2)
            bads.append((t2, p2))
        t2, p2 = copy.deepcopy(target), copy.deepcopy(probe)
        t2["link_session_fingerprint"] = p2["link_session_fingerprint"] = "f" * 64  # both changed consistently still binds
        e.assess_link_evidence(t2, p2)
        for t_bad, p_bad in bads:
            with self.assertRaises(ValueError):
                e.assess_link_evidence(t_bad, p_bad)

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
                "remote_transport": binding, "trials": [{"private_route_rechecked": True, "measurement_window": WINDOW}]}
        e.validate_workload_receipt(good, "ruxbase", "read", 100, binding)
        for bad in (dict(good, status="FAIL"), dict(good, ranked_ready=True),
                    dict(good, rate=10), dict(good, remote_transport={}),
                    dict(good, trials=[{"private_route_rechecked": False, "measurement_window": WINDOW}]),
                    dict(good, trials=[{"private_route_rechecked": True}])):
            with self.assertRaises(ValueError):
                e.validate_workload_receipt(bad, "ruxbase", "read", 100, binding)

    def test_run_success_is_exploratory_observed_never_ranked(self):
        import read_bench as r
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = write_trial_files(root)
            a = args(envelope=str(root / "env.json"), network_observation=str(root / "net.jsonl"),
                     resource_capture=str(root / "capture.json"),
                     fixture_verification=str(root / "verification.json"))
            target, probe = failed_link_receipts()
            def fake_run(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed,
                         mode="read", output=None, remote_admission=None, **kw):
                self.assertIsInstance(remote_admission, e.ExploratoryAdmission)
                binding = remote_admission.validate(origin)
                out = Path(output); out.mkdir(mode=0o700, parents=True, exist_ok=True)
                receipt = {"kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "DIAGNOSTIC_PASS",
                           "ranked_ready": False, "platform": platform, "mode": mode,
                           "rate": rate, "seconds": seconds, "repeat": repeat,
                           "remote_transport": binding,
                           "trials": [{"private_route_rechecked": True, "measurement_window": WINDOW}]}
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
            self.assertEqual(result["fixture_verification"]["verified_rows"], 200700)
            self.assertGreaterEqual(result["resource_alignment"]["covered_seconds"], 8)
            self.assertIs(result["network_observation"]["context_only"], True)
            self.assertIs(result["network_observation"]["latency_subtracted"], False)

    def test_run_failure_remains_visible(self):
        import read_bench as r
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = write_trial_files(root)
            a = args(envelope=str(root / "env.json"), network_observation=str(root / "net.jsonl"),
                     resource_capture=str(root / "capture.json"),
                     fixture_verification=str(root / "verification.json"))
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
                 patch.object(e, "load_fixture", return_value=manifest), \
                 patch.object(r, "run", side_effect=fake_run):
                result = e.run(a, root / "trial")
            self.assertNotEqual(result["status"], "EXPLORATORY_OBSERVED_REVIEW_REQUIRED")
            self.assertFalse(result["ranked_ready"])

    def test_run_stale_network_observations_fail_after_workload(self):
        # EX-03: workload passes but finalized observations do not cover the
        # measured window -> visible FAILED_RECORDED, never success.
        import read_bench as r
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = write_trial_files(root)
            stale = [dict(row, timestamp_ms=row["timestamp_ms"] - 60000)
                     for row in valid_network_rows()]
            (root / "net.jsonl").write_text("".join(json.dumps(x) + "\n" for x in stale))
            a = args(envelope=str(root / "env.json"), network_observation=str(root / "net.jsonl"),
                     resource_capture=str(root / "capture.json"),
                     fixture_verification=str(root / "verification.json"))
            target, probe = failed_link_receipts()
            def fake_run(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed,
                         mode="read", output=None, remote_admission=None, **kw):
                binding = remote_admission.validate(origin)
                out = Path(output); out.mkdir(mode=0o700, parents=True, exist_ok=True)
                (out / "receipt.json").write_text(json.dumps(
                    {"kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "DIAGNOSTIC_PASS",
                     "ranked_ready": False, "platform": platform, "mode": mode,
                     "rate": rate, "seconds": seconds, "repeat": repeat,
                     "remote_transport": binding,
                     "trials": [{"private_route_rechecked": True, "measurement_window": WINDOW}]}))
                return 0
            with patch.object(link, "bind_session", return_value=session()), \
                 patch.object(link, "route"), \
                 patch.object(link, "receipt", side_effect=lambda path: (target, "e" * 64) if path == "t" else (probe, "f" * 64)), \
                 patch.object(link, "secret", return_value="ab" * 32), \
                 patch.object(e, "load_fixture", return_value=manifest), \
                 patch.object(r, "run", side_effect=fake_run):
                result = e.run(a, root / "trial")
            self.assertEqual(result["status"], "FAILED_RECORDED")
            self.assertFalse(result["ranked_ready"])


if __name__ == "__main__":
    unittest.main()
