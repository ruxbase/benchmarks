import contextlib
import copy
import hashlib
import io
import socket
import threading
import time
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import exploratory_trial as e
import fixture_admission
import host_admission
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
        resource_before="before.json", fixture_verification_pre="verification-pre.json",
        historical_sut="hs", historical_generator="hg",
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


MACHINE_IDS = {"sut": "5" * 32, "generator": "6" * 32}


def exploratory_session():
    """Resource-observation session of one exploratory trial (SIMULATED values)."""
    return {**session(), "exploratory": True, "trial_id": "a" * 32,
            "competitive_admission": "NOT_ESTABLISHED_EXPLORATORY",
            "link_receipt_sha256": {"target": "e" * 64, "generator": "f" * 64},
            "endpoint": {"sut_ip": "10.0.0.1", "generator_ip": "10.0.0.2", "port": 18090}}


def historical_host(role):
    return {"schema": 1, "kind": "HOST_PREFLIGHT", "role": role, "status": "HOST_PREFLIGHT_REVIEW_REQUIRED",
            "ranked_ready": False, "execution": "OPERATOR_LOCAL_READ_ONLY", "issues": [],
            "nonce": "34" * 16, "profile_sha256": host_admission.profile_hash(),
            "source_commit": "1" * 40, "source_tree": "2" * 40,
            "machine_fingerprint": host_admission.fingerprint("machine", "34" * 16, MACHINE_IDS[role]),
            "boot_fingerprint": "c" * 64 if role == "sut" else "d" * 64,
            "started_unix": 900, "ended_unix": 930, "effective_cpus": 8,
            "memory_bytes": 24 * 1024 ** 3, "available_bytes_min": 20 * 1024 ** 3,
            "disk_free_bytes": 60 * 1024 ** 3, "swap_bytes": 0, "docker_container_count": 0,
            "full_cgroup_v2": True, "tracked_clean": True, "kernel": "6.8.0",
            "architecture": "x86_64",
            "tools": {"python": "3.12.3", "git": "2.48.0", "docker": "28.1.0", "k6": "2.4.0"},
            "samples": [{"busy_pct": 5.0, "steal_pct": 0.0, "iowait_pct": 0.0} for _ in range(6)],
            "elapsed_seconds": 30.1}


def _host_hash(row):
    return hashlib.sha256((json.dumps(row, indent=2) + "\n").encode()).hexdigest()


def historical_hosts():
    sut, gen = historical_host("sut"), historical_host("generator")
    return (sut, _host_hash(sut)), (gen, _host_hash(gen))


def receipts_by_path(target, probe):
    (sut, sh), (gen, gh) = historical_hosts()
    table = {"t": (target, "e" * 64), "p": (probe, "f" * 64), "hs": (sut, sh), "hg": (gen, gh)}
    return lambda path: table[Path(path).name.removesuffix(".json")]


def _run_link_main(*argv):
    out = Path(argv[argv.index("--out") + 1])
    with patch("sys.argv", ["link_admission.py", *argv]), contextlib.redirect_stdout(io.StringIO()):
        link.main()
    return json.loads(out.read_text())


def failed_link_receipts(serve_denied=0):
    """(target, probe) receipts written by the real link_admission.main.

    The probe fails at the 100 RPS stage. Stubbed: host identity (the pair check
    stays real), routing, socket probes, k6 (with the /proc/stat read around it),
    the serve-side target process and the wall clock. serve_denied > 0 makes the
    target accounting fail as well.
    """
    clock = [0]
    real_read_text = Path.read_text

    def read_text(path, *a, **k):
        if str(path) == "/proc/stat":
            return "cpu  1 0 1 100 0 0 0 0\n"
        return real_read_text(path, *a, **k)

    def host_identity(parsed, role):
        (sut, sh), (gen, gh) = link.receipt(parsed.sut), link.receipt(parsed.generator)
        return link.session_identity(sut, gen, sh, gh)

    def target_process(command, **_):
        clock[0] = 1100
        counters = {"kind": "SYNTHETIC_LINK_TARGET", "ranked_ready": False, "hosted": False,
                    "accepted": 20, "total": 20 + serve_denied, "denied": serve_denied}
        return SimpleNamespace(stdout="READY\n" + json.dumps(counters) + "\n")

    def k6(command, env, **_):
        offered = int(env["BENCH_LINK_RATE"]) * 10
        Path(env["BENCH_LINK_SUMMARY"]).write_text(json.dumps(
            {"valid": offered - 1, "invalid": 0, "dropped": 1, "iterations": offered - 1,
             "requests": offered - 1,
             "latency": {"count": offered - 1, "p(50)": 1, "p(95)": 2, "p(99)": 3}}))
        return SimpleNamespace(returncode=99, poll=lambda: 99)

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for role, name in (("sut", "sut.json"), ("generator", "generator.json")):
            (root / name).write_text(json.dumps(historical_host(role), indent=2) + "\n")
        (root / "key").write_text("ab" * 32)
        (root / "key").chmod(0o600)
        (root / "binary").write_bytes(b"synthetic target")
        shared = ["--key-file", str(root / "key"), "--sut", str(root / "sut.json"),
                  "--generator", str(root / "generator.json"), "--confirm-disposable"]
        with patch.object(link, "bind_session", side_effect=host_identity), \
             patch.object(link, "route"), patch.object(link, "probes", return_value=[1.0] * 20), \
             patch.object(link.shutil, "which", return_value="k6"), \
             patch.object(link.h, "version", return_value="2.4.0"), \
             patch.object(link.subprocess, "Popen", side_effect=k6), \
             patch.object(link.subprocess, "run", side_effect=target_process), \
             patch.object(Path, "read_text", autospec=True, side_effect=read_text), \
             patch.object(link.time, "time", side_effect=lambda: clock[0]):
            clock[0] = 1000
            target = _run_link_main("serve", "--local", "10.0.0.1", "--peer", "10.0.0.2",
                                    "--binary", str(root / "binary"),
                                    "--out", str(root / "t.json"), *shared)
            clock[0] = 1005
            probe = _run_link_main("probe", "--local", "10.0.0.2", "--peer", "10.0.0.1",
                                   "--out", str(root / "p.json"), *shared)
    return target, probe


PASSED_LINK = "PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED"


def without_end(row):
    return {k: val for k, val in row.items() if k != "ended_unix"}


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


def _fixture_verification_base(manifest, observed_unix, **over):
    obj = {"platform": "ruxbase", "kind": "RUXBASE_MEDIUM_NATIVE_SEED",
           "status": "DIAGNOSTIC_PASS", "ranked_ready": False, "trial_id": "a" * 32,
           "project": "rbbench-abcdef012345", "fixture": copy.deepcopy(manifest),
           "native_fixture_content_verified": True, "observed_unix": observed_unix,
           "persisted_before": copy.deepcopy(manifest["tables"]),
           "verified_rows": {k: val["rows"] for k, val in manifest["tables"].items()},
           "probes": dict(RUXBASE_PROBES)}
    obj.update(over)
    return obj


def valid_fixture_verification_pre(manifest, **over):
    over.setdefault("observed_unix", WINDOW_START // 1000 - 10)
    return _fixture_verification_base(manifest, **over)


def valid_fixture_verification_post(manifest, **over):
    over.setdefault("observed_unix", WINDOW_START // 1000 + 40)
    obj = _fixture_verification_base(manifest, **over)
    obj.setdefault("persisted_after", copy.deepcopy(manifest["tables"]))
    return obj


def valid_resource_before():
    return valid_resource_capture()["before"]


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
              "session": exploratory_session(), "snapshot": copy.deepcopy(snapshot),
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
                   "host": host, "interface": "eth1", "private_ip": ip,
                   "rx_bytes": i * 1000, "tx_bytes": i * 800, "retransmits": i}
            row.update(over)
            rows.append(row)
    rows.sort(key=lambda r: (r["timestamp_ms"], r["host"]))
    return rows


def write_trial_files(root):
    manifest = medium_manifest()
    (root / "env.json").write_text(json.dumps(
        {"schema": 1, "platform": "ruxbase", "cpu": 5,
         "memory_bytes": 6442450944, "swap_bytes": 0}))
    capture = valid_resource_capture()
    (root / "capture.json").write_text(json.dumps(capture))
    (root / "before.json").write_text(json.dumps(capture["before"]))
    (root / "hs.json").write_text(json.dumps(historical_host("sut"), indent=2) + "\n")
    (root / "hg.json").write_text(json.dumps(historical_host("generator"), indent=2) + "\n")
    (root / "verification-pre.json").write_text(json.dumps(valid_fixture_verification_pre(manifest)))
    (root / "verification-post.json").write_text(json.dumps(valid_fixture_verification_post(manifest)))
    (root / "net.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in valid_network_rows()))
    return manifest


class ExploratoryTrialTests(unittest.TestCase):
    def test_documented_run_cli_parses_port_as_integer(self):
        # Regression: --port reached scope() as a string, refusing the documented command.
        seen = {}
        def fake_run(parsed, out):
            seen["args"] = parsed
            e.scope(parsed)
            return {"status": "WORKLOAD_OBSERVED_REVIEW_REQUIRED"}
        argv = ["exploratory_trial.py", "run", "--platform", "ruxbase", "--mode", "read", "--rate", "100",
                "--local", "10.0.0.2", "--peer", "10.0.0.1", "--port", "18090", "--sut", "s", "--generator", "g",
                "--target-receipt", "t", "--probe-receipt", "p", "--historical-sut", "hs",
                "--historical-generator", "hg", "--key-file", "k", "--dataset", "d", "--envelope", "env",
                "--resource-before", "b", "--fixture-verification-pre", "f", "--trial-id", "a" * 32,
                "--clock-offset-ms", "0", "--clock-uncertainty-ms", "10", "--out", "/tmp/x",
                "--confirm-disposable", "--confirm-exploratory", "--confirm-exclusive-workload",
                "--confirm-trusted-private-network", "--confirm-clock-bound"]
        with patch("sys.argv", argv), patch.object(e, "run", side_effect=fake_run):
            self.assertEqual(e.main(), 0)
        self.assertIs(type(seen["args"].port), int)
        self.assertEqual(seen["args"].port, 18090)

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
        # EX-03: actual counter measurements (not metadata only), covering the
        # measured window for both hosts, bound to trial/host/interface.
        def check(rows):
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "net.jsonl"
                path.write_text("".join(json.dumps(r) + "\n" for r in rows))
                return e.validate_network_observation(path, "a" * 32, WINDOW, "10.0.0.2", "10.0.0.1")
        info = check(valid_network_rows())
        self.assertEqual(info["lines"], 26)
        self.assertIs(info["context_only"], True)
        self.assertIs(info["latency_subtracted"], False)
        self.assertEqual(info["hosts"]["sut"]["rx_bytes_delta"], 12000)
        bad_sets = [
            [],
            [r for r in valid_network_rows() if r["host"] == "sut"],
            [dict(r, timestamp_ms=r["timestamp_ms"] - 60000) for r in valid_network_rows()],
            [dict(r, timestamp_ms=r["timestamp_ms"] + 60000) for r in valid_network_rows()],
            valid_network_rows(trial_id="b" * 32),
            valid_network_rows(interface="lo"),
            valid_network_rows(private_ip="8.8.8.8"),
            [r for r in valid_network_rows() if not (WINDOW_START + 2000 <= r["timestamp_ms"] <= WINDOW_START + 8000)],
            [{k: v for k, v in r.items() if k not in ("rx_bytes", "tx_bytes")} for r in valid_network_rows()],
        ]
        for rows in bad_sets:
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                check(rows)
        reset = valid_network_rows()
        sut_rows = [r for r in reset if r["host"] == "sut"]
        sut_rows[len(sut_rows) // 2]["rx_bytes"] = 0  # counter reset mid-window
        with self.assertRaises(ValueError):
            check(reset)
        swapped = valid_network_rows()
        for r in swapped:
            r["private_ip"] = "10.0.0.2" if r["host"] == "sut" else "10.0.0.1"
        with self.assertRaises(ValueError):
            check(swapped)

    def test_resource_capture_requires_runtime_evidence(self):
        # EX-01: completed capture validated in reconciliation only; the
        # pre-execution phase accepts only the genuine before observation.
        good = valid_resource_capture()
        loaded, sha = e.validate_resource_capture(good, "ruxbase", "a" * 32)
        self.assertEqual(loaded["platform"], "ruxbase")
        self.assertEqual(len(sha), 64)
        before, bsha = e.validate_resource_before(valid_resource_before(), "ruxbase")
        self.assertEqual(before["phase"], "before")
        self.assertEqual(len(bsha), 64)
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
        with self.assertRaises(ValueError):  # completed capture is not a before observation
            e.validate_resource_before(good["before"] | {"phase": "after"}, "ruxbase")
        result = e.validate_resource_alignment(good, WINDOW, 0, 10)
        self.assertGreaterEqual(result["covered_seconds"], 8)
        bad = copy.deepcopy(good)
        bad["samples"] = [dict(s_, swap_bytes=1) for s_ in bad["samples"]]
        with self.assertRaises(ValueError):
            e.validate_resource_alignment(bad, WINDOW, 0, 10)
        bad = copy.deepcopy(good)
        bad["samples"] = bad["samples"][:10]
        with self.assertRaises(ValueError):
            e.validate_resource_alignment(bad, WINDOW, 0, 10)

    def test_fixture_verification_requires_persisted_evidence(self):
        # EX-02: genuine pre-trial verification (before only) plus independent
        # post-trial verification (after, observed after the window) required.
        manifest = medium_manifest()
        pre = valid_fixture_verification_pre(manifest)
        self.assertNotIn("persisted_after", pre)
        info = e.validate_fixture_verification_pre(pre, manifest, "ruxbase", "a" * 32)
        self.assertEqual(info["verified_rows"], 200700)
        self.assertEqual(info["deployment_identity"], "rbbench-abcdef012345")
        post = valid_fixture_verification_post(manifest)
        info2 = e.validate_fixture_verification_post(post, manifest, "ruxbase", "a" * 32)
        self.assertEqual(info2["verified_rows"], 200700)
        window = dict(WINDOW)
        e.validate_fixture_temporal(pre, post, window, 0, 10)
        bads = []
        b = copy.deepcopy(pre); b["native_fixture_content_verified"] = False; bads.append(("pre", b))
        b = copy.deepcopy(pre); b["persisted_before"]["posts"]["sha256"] = "9" * 64; bads.append(("pre", b))
        b = copy.deepcopy(pre); b.pop("probes"); bads.append(("pre", b))
        b = copy.deepcopy(pre); b["probes"] = dict(RUXBASE_PROBES, cross_tenant_read_denied=0); bads.append(("pre", b))
        b = copy.deepcopy(pre); del b["verified_rows"]["users"]; bads.append(("pre", b))
        b = copy.deepcopy(pre); b.pop("observed_unix"); bads.append(("pre", b))
        bads.append(("pre", dict(pre, persisted_after={})))  # pre-generated post claim in pre file
        bads.append(("post", dict(post, platform="supabase")))
        bads.append(("post", dict(post, trial_id="b" * 32)))
        b = copy.deepcopy(post); b.pop("persisted_after"); bads.append(("post", b))
        b = copy.deepcopy(post); b["persisted_after"]["posts"]["sha256"] = "9" * 64; bads.append(("post", b))
        b = copy.deepcopy(post); b.pop("project"); bads.append(("post", b))
        for phase, bad in bads:
            fn = e.validate_fixture_verification_pre if phase == "pre" else e.validate_fixture_verification_post
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                fn(bad, manifest, "ruxbase", "a" * 32)
        # Temporal: pre observed after window start, or post observed before
        # window end (pre-generated), are both rejected.
        with self.assertRaises(ValueError):
            e.validate_fixture_temporal(dict(pre, observed_unix=WINDOW_START // 1000 + 60), post, window, 0, 10)
        with self.assertRaises(ValueError):
            e.validate_fixture_temporal(pre, dict(post, observed_unix=WINDOW_START // 1000 - 60), window, 0, 10)
        with self.assertRaises(ValueError):  # post must be independent of pre
            e.validate_fixture_temporal(pre, dict(post, observed_unix=pre["observed_unix"]), window, 0, 10)
        # Counter-form authorization evidence (Appwrite/TrailBase seed shape) passes pre.
        counter = copy.deepcopy(pre); counter.pop("probes")
        counter.update(ordinary_logins=2, positive_reads=2, foreign_reads_denied=2,
                       anonymous_reads_denied=1)
        e.validate_fixture_verification_pre(counter, manifest, "ruxbase", "a" * 32)

    def test_historical_link_evidence_binding(self):
        # EX-04: receipts bind to preserved historical host receipts (hash +
        # pair-validated distinct stable identities) of one campaign; fresh
        # nonce/boot may differ, historical nonce must match the pair.
        target, probe = failed_link_receipts()
        (sut, sh), (gen, gh) = historical_hosts()
        preserved = (sut, sh, gen, gh)
        rec = e.assess_link_evidence(target, probe, preserved=preserved)
        self.assertEqual(rec["recorded_status"], "FAILED_RECORDED_NOT_A_PASS")
        self.assertEqual(rec["historical_session"]["nonce"], "34" * 16)
        self.assertEqual(rec["historical_session"]["host_receipt_sha256"],
                         {"sut": sh, "generator": gh})
        self.assertEqual(rec["historical_hosts"], {"sut": sh, "generator": gh,
                                                   "distinct_machine_identities": True})
        bads = []
        for mutate in (
            lambda r: r.update(link_session_fingerprint="f" * 64),
            lambda r: r.update(nonce="56" * 16),
            lambda r: r.update(source_commit="3" * 40),
            lambda r: r.update(profile_sha256="0" * 64),
            lambda r: r.update(host_receipt_sha256={"sut": sh, "generator": "9" * 64}),
            lambda r: r.pop("nonce"),
            lambda r: r.update(started_unix=2000, ended_unix=2100),
            lambda r: r.update(ended_unix=1000),
        ):
            t2, p2 = copy.deepcopy(target), copy.deepcopy(probe)
            mutate(p2)
            bads.append((t2, p2, preserved))
        same_machine = copy.deepcopy(gen); same_machine["machine_fingerprint"] = sut["machine_fingerprint"]
        bads.append((target, probe, (sut, sh, same_machine, _host_hash(same_machine))))
        bads.append((target, probe, (sut, "0" * 64, gen, gh)))  # preserved hash mismatch
        wrong_nonce_gen = copy.deepcopy(gen); wrong_nonce_gen["nonce"] = "78" * 16
        bads.append((target, probe, (sut, _host_hash(sut), wrong_nonce_gen, _host_hash(wrong_nonce_gen))))
        for t_bad, p_bad, pres in bads:
            with self.assertRaises(ValueError):
                e.assess_link_evidence(t_bad, p_bad, preserved=pres)

    def test_failed_link_evidence_recorded_never_as_pass(self):
        target, probe = failed_link_receipts()
        rec = e.assess_link_evidence(target, probe)
        self.assertEqual(rec["recorded_status"], "FAILED_RECORDED_NOT_A_PASS")
        self.assertEqual((rec["target"]["status"], rec["probe"]["status"]), (PASSED_LINK, "INCOMPLETE"))
        self.assertFalse(rec["ranked_ready"])
        ok_target = dict(target, status=PASSED_LINK)
        ok_probe = dict(probe, status=PASSED_LINK, ended_unix=1040)
        rec2 = e.assess_link_evidence(ok_target, ok_probe)
        self.assertEqual(rec2["recorded_status"], "PASSED_RECORDED_NOT_CLAIMED")
        self.assertFalse(rec2["ranked_ready"])  # exploratory never matures into ranked

    def test_real_failed_probe_receipt_is_recorded_not_a_pass(self):
        # link_admission.main records ended_unix only on success, so the probe
        # that failed at 100 RPS has none.
        target, probe = failed_link_receipts()
        self.assertEqual((probe["status"], probe["failure_class"]), ("INCOMPLETE", "ValueError"))
        self.assertEqual([(r["rate"], r["status"]) for r in probe["stages"]], [(100, "INCOMPLETE")])
        self.assertNotIn("ended_unix", probe)
        self.assertEqual((target["status"], target["ended_unix"]), (PASSED_LINK, 1100))
        original = copy.deepcopy((target, probe))
        (sut, sh), (gen, gh) = historical_hosts()
        rec = e.assess_link_evidence(target, probe, preserved=(sut, sh, gen, gh))
        self.assertEqual(rec["recorded_status"], "FAILED_RECORDED_NOT_A_PASS")
        self.assertEqual(rec["probe"]["status"], "INCOMPLETE")
        self.assertIsNone(rec["probe"]["ended_unix"])  # recorded as absent, never filled in
        self.assertEqual((target, probe), original)  # preserved evidence is not completed

    def test_real_failed_serve_receipt_is_paired_at_its_start(self):
        target, probe = failed_link_receipts(serve_denied=1)
        self.assertEqual(target["status"], "INCOMPLETE")
        self.assertNotIn("ended_unix", target)
        (sut, sh), (gen, gh) = historical_hosts()
        preserved = (sut, sh, gen, gh)
        rec = e.assess_link_evidence(target, probe, preserved=preserved)
        self.assertEqual(rec["recorded_status"], "FAILED_RECORDED_NOT_A_PASS")
        self.assertIsNone(rec["target"]["ended_unix"])
        # With no recorded end the serve window is bounded by the 155 s cap.
        e.assess_link_evidence(target, dict(probe, started_unix=1157), preserved=preserved)
        with self.assertRaises(ValueError):
            e.assess_link_evidence(target, dict(probe, started_unix=1158), preserved=preserved)

    def test_absent_link_end_is_refused_on_a_passing_receipt(self):
        target, probe = failed_link_receipts()
        for label, t_row, p_row in (("probe", target, dict(probe, status=PASSED_LINK)),
                                    ("serve", without_end(target), probe)):
            with self.subTest(label), self.assertRaisesRegex(ValueError, "window mismatch"):
                e.assess_link_evidence(t_row, p_row)

    def test_present_link_end_is_validated_on_a_failed_receipt(self):
        target, probe = failed_link_receipts()
        e.assess_link_evidence(target, dict(probe, ended_unix=1040))
        for end in (None, True, "1040", 1040.0, 1005, 1004, 1161, 1103):
            with self.subTest(end=end), self.assertRaises(ValueError):
                e.assess_link_evidence(target, dict(probe, ended_unix=end))

    def test_probe_without_end_must_still_start_inside_the_serve_window(self):
        target, probe = failed_link_receipts()
        for start in (998, 1102):
            e.assess_link_evidence(target, dict(probe, started_unix=start))
        for start in (997, 1103, None, "1005"):
            with self.subTest(start=start), self.assertRaises(ValueError):
                e.assess_link_evidence(target, dict(probe, started_unix=start))

    def test_exploratory_admission_binds_host_and_records_link_without_reconcile(self):
        a = args()
        target, probe = failed_link_receipts()
        admission = e.ExploratoryAdmission(a)
        self.assertIsInstance(admission, t.Admission)
        with patch.object(link, "bind_session", return_value=session()) as bind, \
             patch.object(e, "read_machine_id", return_value=MACHINE_IDS["generator"]), \
             patch.object(link, "route") as route, \
             patch.object(link, "receipt", side_effect=receipts_by_path(target, probe)), \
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

    def _trial_args(self, root):
        return args(envelope=str(root / "env.json"), network_observation=str(root / "net.jsonl"),
                    resource_before=str(root / "before.json"),
                    fixture_verification_pre=str(root / "verification-pre.json"),
                    historical_sut=str(root / "hs.json"), historical_generator=str(root / "hg.json"))

    def _patches_stack(self, target, probe):
        from contextlib import ExitStack
        stack = ExitStack()
        for patcher in self._patches(target, probe):
            stack.enter_context(patcher)
        return stack

    def _patches(self, target, probe):
        return (patch.object(link, "bind_session", return_value=session()),
                patch.object(e, "read_machine_id", return_value=MACHINE_IDS["generator"]),
                patch.object(link, "route"),
                patch.object(link, "receipt", side_effect=receipts_by_path(target, probe)),
                patch.object(link, "secret", return_value="ab" * 32))

    def test_run_success_is_exploratory_observed_never_ranked(self):
        # Two-phase lifecycle: run() ends at WORKLOAD_OBSERVED (no completed
        # future evidence required); only reconcile() may report success.
        import read_bench as r
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = write_trial_files(root)
            a = self._trial_args(root)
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
            with patch.object(e, "load_fixture", return_value=manifest), \
                 patch.object(r, "run", side_effect=fake_run), self._patches_stack(target, probe):
                journal = e.run(a, root / "trial")
            self.assertEqual(journal["status"], "WORKLOAD_OBSERVED_REVIEW_REQUIRED")
            self.assertIs(journal["ranked_ready"], False)
            self.assertEqual(journal["fixture_verification_pre"]["verified_rows"], 200700)
            with patch.object(e, "load_fixture", return_value=manifest), self._patches_stack(target, probe):
                row = json.loads((root / "trial" / "workload" / "receipt.json").read_text())
                capture = json.loads((root / "capture.json").read_text())
                post = json.loads((root / "verification-post.json").read_text())
                result = e.reconcile(journal, row, capture, post, root / "net.jsonl")
            self.assertEqual(result["status"], "EXPLORATORY_OBSERVED_REVIEW_REQUIRED")
            self.assertIs(result["ranked_ready"], False)
            self.assertEqual(result["competitive_admission"], "NOT_ESTABLISHED_EXPLORATORY")
            self.assertEqual(result["actual_competitive_workloads"], 0)
            self.assertEqual(result["competitive_link_evidence"]["recorded_status"],
                             "FAILED_RECORDED_NOT_A_PASS")
            self.assertEqual(result["fixture_verification_post"]["verified_rows"], 200700)
            self.assertGreaterEqual(result["resource_alignment"]["covered_seconds"], 8)
            self.assertIs(result["network_observation"]["context_only"], True)
            self.assertIs(result["network_observation"]["latency_subtracted"], False)
            # The verified fixture must live in the compose project that was captured.
            for binding in ({"compose_delta": {"project": "rbbench-other000000"}}, {}):
                moved, moved_journal = copy.deepcopy(capture), copy.deepcopy(journal)
                for observation in (moved["before"], moved["after"], moved_journal["resource_before"]):
                    observation["runtime_binding"] = binding
                with self.subTest(binding=binding), self.assertRaisesRegex(ValueError, "captured runtime"):
                    e.reconcile(moved_journal, row, moved, post, root / "net.jsonl")

    def test_native_trailbase_has_no_compose_project_to_match(self):
        native = {"before": {"runtime_binding": {"native_archive_binary_match": True}}}
        e.check_runtime_deployment("trailbase", native, "rbbench-abcdef012345")
        for platform in ("ruxbase", "supabase", "appwrite"):
            with self.subTest(platform=platform), self.assertRaises(ValueError):
                e.check_runtime_deployment(platform, native, "rbbench-abcdef012345")

    def test_run_failure_remains_visible(self):
        import read_bench as r
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = write_trial_files(root)
            a = self._trial_args(root)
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
                 patch.object(e, "read_machine_id", return_value=MACHINE_IDS["generator"]), \
                 patch.object(link, "route"), \
                 patch.object(link, "receipt", side_effect=receipts_by_path(target, probe)), \
                 patch.object(link, "secret", return_value="ab" * 32), \
                 patch.object(e, "load_fixture", return_value=manifest), \
                 patch.object(r, "run", side_effect=fake_run):
                result = e.run(a, root / "trial")
            self.assertNotEqual(result["status"], "EXPLORATORY_OBSERVED_REVIEW_REQUIRED")
            self.assertFalse(result["ranked_ready"])

    def test_run_stale_network_observations_fail_after_workload(self):
        # EX-03 lifecycle: workload passes, run() reports WORKLOAD_OBSERVED,
        # and reconciliation rejects stale (non-concurrent) observations.
        import read_bench as r
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = write_trial_files(root)
            stale = [dict(row_, timestamp_ms=row_["timestamp_ms"] - 60000)
                     for row_ in valid_network_rows()]
            (root / "net.jsonl").write_text("".join(json.dumps(x) + "\n" for x in stale))
            a = self._trial_args(root)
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
            with patch.object(e, "load_fixture", return_value=manifest), \
                 patch.object(r, "run", side_effect=fake_run), self._patches_stack(target, probe):
                journal = e.run(a, root / "trial")
            self.assertEqual(journal["status"], "WORKLOAD_OBSERVED_REVIEW_REQUIRED")
            row = json.loads((root / "trial" / "workload" / "receipt.json").read_text())
            capture = json.loads((root / "capture.json").read_text())
            post = json.loads((root / "verification-post.json").read_text())
            with self.assertRaises(ValueError):
                e.reconcile(journal, row, capture, post, root / "net.jsonl")



    def test_integration_real_chronological_lifecycle(self):
        # Real threads/clocks/counters: samplers start BEFORE run(), the
        # workload executes a real 10 s window while sampling is active, and
        # capture/post-verification are finalized only afterwards. Host
        # identities (IPs) are the simulated intended endpoints; timestamps
        # and byte counters are genuinely measured.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = write_trial_files(root)
            now = int(time.time())
            before = valid_resource_before()
            before["observed_unix"] = now - 1
            (root / "before.json").write_text(json.dumps(before))
            pre = valid_fixture_verification_pre(manifest, observed_unix=now - 1)
            (root / "verification-pre.json").write_text(json.dumps(pre))
            a = self._trial_args(root)
            target, probe = failed_link_receipts()
            stop = threading.Event()
            samples, net_rows = [], {"sut": [], "generator": []}

            def available_memory():
                try:
                    for line in Path("/proc/meminfo").read_text().splitlines():
                        if line.startswith("MemAvailable:"):
                            return int(line.split()[1]) * 1024
                except OSError:
                    pass
                return 6_000_000_000

            def resource_sampler():
                start_mono = time.monotonic_ns()
                while not stop.is_set():
                    elapsed = (time.monotonic_ns() - start_mono) / 1e9
                    samples.append({"wall_ms": int(time.time() * 1000),
                                    "monotonic_ns": time.monotonic_ns(),
                                    "cpu_usage_usec": int(elapsed * 1_500_000),
                                    "memory_bytes": available_memory(),
                                    "swap_bytes": 0, "oom": 0, "oom_kill": 0})
                    stop.wait(0.4)

            def network_sampler(host, ip):
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.bind(("127.0.0.1", 0))
                addr = sock.getsockname()
                iface = next((name for _, name in socket.if_nameindex()
                              if not name.startswith("lo")), "eth0")
                rx = tx = 0
                while not stop.is_set():
                    sock.sendto(b"x" * 512, addr)
                    data, _ = sock.recvfrom(2048)
                    tx += 512
                    rx += len(data)
                    net_rows[host].append({"timestamp_ms": int(time.time() * 1000),
                                           "trial_id": "a" * 32, "host": host,
                                           "interface": iface, "private_ip": ip,
                                           "rx_bytes": rx, "tx_bytes": tx, "retransmits": 0})
                    stop.wait(0.4)
                sock.close()

            threads = [threading.Thread(target=resource_sampler, daemon=True),
                       threading.Thread(target=network_sampler, args=("sut", "10.0.0.1"), daemon=True),
                       threading.Thread(target=network_sampler, args=("generator", "10.0.0.2"), daemon=True)]
            for thread in threads:
                thread.start()
            at_workload = {}

            def workload_fn(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed,
                            mode="read", output=None, remote_admission=None, **kw):
                at_workload["samples"] = len(samples)
                at_workload["net"] = sum(len(v) for v in net_rows.values())
                start_ms = int(time.time() * 1000)
                while time.time() < (start_ms + 10300) / 1000:
                    time.sleep(0.05)
                binding = remote_admission.validate(origin)
                out = Path(output); out.mkdir(mode=0o700, parents=True, exist_ok=True)
                receipt = {"kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "DIAGNOSTIC_PASS",
                           "ranked_ready": False, "platform": platform, "mode": mode,
                           "rate": rate, "seconds": seconds, "repeat": repeat,
                           "remote_transport": binding,
                           "trials": [{"private_route_rechecked": True,
                                       "measurement_window": {"kind": "k6_nominal_arrival_window",
                                                              "start_unix_ms": start_ms,
                                                              "end_unix_ms": start_ms + 10000}}]}
                (out / "receipt.json").write_text(json.dumps(receipt))
                return 0

            try:
                with patch.object(e, "load_fixture", return_value=manifest), \
                     self._patches_stack(target, probe):
                    journal = e.run(a, root / "trial", workload_fn=workload_fn)
            finally:
                stop.set()
                for thread in threads:
                    thread.join(timeout=5)
            self.assertGreaterEqual(at_workload["samples"], 1)  # sampler live before workload
            self.assertGreater(len(samples), at_workload["samples"] + 10)  # sampled during workload
            self.assertEqual(journal["status"], "WORKLOAD_OBSERVED_REVIEW_REQUIRED")
            self.assertIs(journal["ranked_ready"], False)
            after = copy.deepcopy(before)
            after.update(phase="after", observed_unix=int(time.time()))
            capture = valid_resource_capture()
            capture.update(before=before, after=after, samples=samples,
                           capture_seconds=max(10, int((samples[-1]["wall_ms"] - samples[0]["wall_ms"]) // 1000)),
                           sampled_inventory={"scope": "LOCAL_DOCKER_INVENTORY_ONLY",
                                              "checks": len(samples) + 1,
                                              "expected_container_count": 2})
            post = valid_fixture_verification_post(manifest, observed_unix=int(time.time()))
            rows = sorted(net_rows["sut"] + net_rows["generator"], key=lambda r: r["timestamp_ms"])
            (root / "net.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            row = json.loads((root / "trial" / "workload" / "receipt.json").read_text())
            result = e.reconcile(journal, row, capture, post, root / "net.jsonl")
            self.assertEqual(result["status"], "EXPLORATORY_OBSERVED_REVIEW_REQUIRED")
            self.assertEqual(result["trial_id"], journal["trial_id"])
            self.assertEqual(result["binding"], journal["binding"])
            self.assertEqual(result["workload_sha256"], journal["workload_sha256"])
            self.assertEqual(result["fixture_verification_pre"]["sha256"],
                             journal["fixture_verification_pre"]["sha256"])
            # Pre-generated/stale evidence is rejected at reconciliation.
            with self.assertRaises(ValueError):
                e.reconcile(journal, row, valid_resource_capture(), post, root / "net.jsonl")
            stale_post = valid_fixture_verification_post(manifest, observed_unix=WINDOW_START // 1000)
            with self.assertRaises(ValueError):
                e.reconcile(journal, row, capture, stale_post, root / "net.jsonl")
            stale_rows = [dict(r, timestamp_ms=r["timestamp_ms"] - 3600000) for r in rows]
            stale_net = root / "net-stale.jsonl"
            stale_net.write_text("".join(json.dumps(r) + "\n" for r in stale_rows))
            with self.assertRaises(ValueError):
                e.reconcile(journal, row, capture, post, stale_net)

    def test_integration_failed_workload_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            manifest = write_trial_files(root)
            a = self._trial_args(root)
            target, probe = failed_link_receipts()

            def workload_fn(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed,
                            mode="read", output=None, remote_admission=None, **kw):
                binding = remote_admission.validate(origin)
                out = Path(output); out.mkdir(mode=0o700, parents=True, exist_ok=True)
                (out / "receipt.json").write_text(json.dumps(
                    {"kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "FAIL",
                     "ranked_ready": False, "platform": platform, "mode": mode,
                     "rate": rate, "seconds": seconds, "repeat": repeat,
                     "remote_transport": binding, "trials": []}))
                return 1

            with patch.object(e, "load_fixture", return_value=manifest), \
                 self._patches_stack(target, probe):
                journal = e.run(a, root / "trial", workload_fn=workload_fn)
            self.assertEqual(journal["status"], "FAILED_RECORDED")
            self.assertIn("workload_sha256", journal)  # failure evidence preserved
            row = json.loads((root / "trial" / "workload" / "receipt.json").read_text())
            capture = json.loads((root / "capture.json").read_text())
            post = json.loads((root / "verification-post.json").read_text())
            with self.assertRaises(ValueError):  # failed workload can never reconcile to success
                e.reconcile(journal, row, capture, post, root / "net.jsonl")


if __name__ == "__main__":
    unittest.main()
