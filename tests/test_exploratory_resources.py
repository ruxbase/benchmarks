"""Integration closure: exploratory SUT resource capture (non-ranked).

Provenance of inputs in this file:
* REAL: file parsing, link.receipt hashing, host_admission.pair, fingerprint
  recomputation, link.reconcile (competitive rejection), vps_envelope.capture /
  remote_resources.capture control flow, the exploratory_resources.main CLI,
  exploratory_trial.run / reconcile, threads, wall clocks and a 10 s window.
* SIMULATED (no Linux cgroup/Docker/VPS here): the cgroup snapshot
  (platform_envelope._capture), the cgroup sampler (FakeSampler, same interface
  as remote_resources.InventorySampler), the current host probes
  (live_host / machine-id / ip route), the k6 workload body, fixture
  verification receipts and network counter rows.
"""
import copy
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import exploratory_resources as ex
import exploratory_trial as e
import host_admission as h
import link_admission as link
import remote_resources as rr
import vps_envelope as v

import test_exploratory_trial as t

TRIAL = "a" * 32
FRESH_NONCE = "78" * 16
FRESH_COMMIT, FRESH_TREE = "9" * 40, "8" * 40
SUT_IP, GEN_IP, API_PORT = "10.0.0.1", "10.0.0.2", 18090


def fresh_host(role, now, **over):
    row = t.historical_host(role)
    row.update(nonce=FRESH_NONCE, source_commit=FRESH_COMMIT, source_tree=FRESH_TREE,
               machine_fingerprint=h.fingerprint("machine", FRESH_NONCE, t.MACHINE_IDS[role]),
               boot_fingerprint=h.fingerprint("boot", FRESH_NONCE, ("7" if role == "sut" else "4") * 32),
               started_unix=now - 60, ended_unix=now - 30)
    row.update(over)
    return row


def write_json(path, value, indent=None):
    Path(path).write_text(json.dumps(value, indent=indent) + ("\n" if indent else ""))


def world(root, now=None, **over):
    """Preserved failed link evidence + fresh Host Pair receipts on disk."""
    now = int(time.time()) if now is None else now
    root = Path(root)
    target, probe = t.failed_link_receipts()
    write_json(root / "t.json", target)
    write_json(root / "p.json", probe)
    write_json(root / "hs.json", t.historical_host("sut"), indent=2)
    write_json(root / "hg.json", t.historical_host("generator"), indent=2)
    write_json(root / "sut.json", fresh_host("sut", now, **over.get("sut", {})), indent=2)
    write_json(root / "generator.json", fresh_host("generator", now, **over.get("generator", {})), indent=2)
    return root


def bind_args(root, **over):
    base = dict(local=SUT_IP, peer=GEN_IP, api_port=API_PORT, trial_id=TRIAL,
                sut=str(root / "sut.json"), generator=str(root / "generator.json"),
                target_receipt=str(root / "t.json"), probe_receipt=str(root / "p.json"),
                historical_sut=str(root / "hs.json"), historical_generator=str(root / "hg.json"),
                confirm_disposable=True, confirm_exploratory=True,
                confirm_exclusive_workload=True, confirm_trusted_private_network=True)
    base.update(over)
    return SimpleNamespace(**base)


def sut_probes(machine_id=t.MACHINE_IDS["sut"]):
    """Simulated current-host probes for the SUT (real code runs on Linux only)."""
    return (patch.object(e, "read_machine_id", return_value=machine_id),
            patch.object(link, "route"), patch.object(v, "live_host"))


class enter_all:
    def __init__(self, *patchers):
        self.patchers = patchers

    def __enter__(self):
        for patcher in self.patchers:
            patcher.start()

    def __exit__(self, *exc):
        for patcher in reversed(self.patchers):
            patcher.stop()


def competitive_args(root, **over):
    base = dict(confirm_disposable=True, platform="ruxbase", phase="before",
                sut=str(root / "sut.json"), generator=str(root / "generator.json"),
                target_receipt=str(root / "t.json"), probe_receipt=str(root / "p.json"),
                project="rbbench-abcdef012345", original="o", effective="f",
                binary=None, archive=None, port=None, pid=None)
    base.update(over)
    return SimpleNamespace(**base)


class FakeSampler:
    """SIMULATED cgroup sampler; same interface as remote_resources.InventorySampler.
    Wall/monotonic clocks and thread are real; counters are synthetic."""
    instances = []
    fail_on_stop = False

    def __init__(self, receipt):
        self.receipt, self.samples, self.error = receipt, [], None
        self.inventory_checks, self.running, self.sample_cap = 0, False, 120
        self._stop, self._thread = threading.Event(), None
        FakeSampler.instances.append(self)

    def _sample(self, t0):
        self.samples.append({"wall_ms": int(time.time() * 1000), "monotonic_ns": time.monotonic_ns(),
                             "cpu_usage_usec": int((time.monotonic() - t0) * 1_500_000),
                             "memory_bytes": 100000, "swap_bytes": 0, "oom": 0, "oom_kill": 0})

    def start(self):
        t0 = time.monotonic()
        self._sample(t0)
        self.running = True

        def loop():
            while not self._stop.wait(0.4):
                self._sample(t0)
        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(5)
        self.running = False
        self.inventory_checks = len(self.samples) + 1
        if FakeSampler.fail_on_stop:
            self.error = "ValueError"


def cli_argv(root, **over):
    opts = {"--local": SUT_IP, "--peer": GEN_IP, "--api-port": str(API_PORT),
            "--sut": root / "sut.json", "--generator": root / "generator.json",
            "--target-receipt": root / "t.json", "--probe-receipt": root / "p.json",
            "--historical-sut": root / "hs.json", "--historical-generator": root / "hg.json",
            "--trial-id": TRIAL, "--platform": "ruxbase", "--project": "rbbench-abcdef012345",
            "--original": "original.json", "--effective": "effective.json",
            "--out": root / "capture.json", "--before-out": root / "before-observation.json"}
    opts.update(over)
    argv = ["capture"]
    for key, value in opts.items():
        argv += [key, str(value)]
    return argv + ["--confirm-disposable", "--confirm-exploratory",
                   "--confirm-exclusive-workload", "--confirm-trusted-private-network"]


def snapshot_patches():
    """SIMULATED actual-runtime inputs: cgroup snapshot and compose model delta."""
    return (patch.object(v.p, "_capture", side_effect=lambda *a, **k: t.valid_snapshot()),
            patch.object(v, "verify_model",
                         side_effect=lambda platform, original, effective: {
                             "kind": "VPS_RESOURCE_MODEL_DELTA", "project": "rbbench-abcdef012345",
                             "platform": platform}),
            patch.object(v, "guard"), patch.object(rr, "InventorySampler", FakeSampler))


class CompetitiveRejectionTests(unittest.TestCase):
    def test_competitive_capture_rejects_preserved_failed_link_admission(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            with patch.object(v, "guard"), patch.object(v.p, "_capture") as snapshot:
                with self.assertRaisesRegex(ValueError, "link evidence session mismatch"):
                    v.capture(competitive_args(root))
            snapshot.assert_not_called()

    def test_competitive_capture_rejects_incomplete_receipts_of_the_fresh_session(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            sut, sh = link.receipt(root / "sut.json")
            gen, gh = link.receipt(root / "generator.json")
            identity = link.session_identity(sut, gen, sh, gh)
            common = {**identity, "kind": "PRIVATE_LINK_GENERATOR_DIAGNOSTIC", "ranked_ready": False,
                      "profile_sha256": link.profile_hash(), "status": "INCOMPLETE",
                      "link_session_fingerprint": "d" * 64,
                      "started_unix": int(time.time()) - 100, "ended_unix": int(time.time()) - 50}
            write_json(root / "t.json", {**common, "mode": "serve"})
            write_json(root / "p.json", {**common, "mode": "probe"})
            with patch.object(v, "guard"), patch.object(v.p, "_capture") as snapshot:
                with self.assertRaisesRegex(ValueError, "link evidence session mismatch"):
                    v.capture(competitive_args(root))
            snapshot.assert_not_called()

    def test_competitive_cli_exposes_no_exploratory_binder(self):
        import contextlib
        import io
        self.assertEqual(v.capture.__defaults__, (None,))  # default binder is the competitive session
        out = io.StringIO()
        with patch("sys.argv", ["remote_resources.py", "capture", "--help"]), \
             contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            rr.main()
        self.assertNotIn("historical", out.getvalue())
        self.assertNotIn("exploratory", out.getvalue())

    def test_competitive_reconciliation_refuses_exploratory_captures(self):
        for capture in ({"exploratory": True}, {"before": {"session": {"exploratory": True}}}):
            with self.subTest(capture=capture):
                with self.assertRaisesRegex(ValueError, "exploratory capture is not competitive"):
                    rr.reconcile({}, capture, 0, 10, {})
                with self.assertRaisesRegex(ValueError, "exploratory capture is not competitive"):
                    rr.reconcile_feature({}, capture, 0, 10)


class ExploratoryBindingTests(unittest.TestCase):
    def test_preserved_failed_link_evidence_accepted_but_never_a_pass(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            hist_nonce = t.historical_host("sut")["nonce"]
            self.assertNotEqual(hist_nonce, FRESH_NONCE)  # fresh nonce differs from historical
            self.assertNotEqual(t.historical_host("sut")["boot_fingerprint"],
                                fresh_host("sut", int(time.time()))["boot_fingerprint"])
            with enter_all(*sut_probes()), \
                 patch.object(link, "reconcile", side_effect=AssertionError("competitive reconcile called")):
                sut, session = ex.bind_exploratory(bind_args(root))
            self.assertEqual(session["link_evidence_status"], "FAILED_RECORDED_NOT_A_PASS")
            self.assertIs(session["exploratory"], True)
            self.assertEqual(session["competitive_admission"], "NOT_ESTABLISHED_EXPLORATORY")
            self.assertEqual(session["trial_id"], TRIAL)
            self.assertEqual(session["source_commit"], FRESH_COMMIT)
            self.assertEqual(session["nonce"], FRESH_NONCE)
            self.assertEqual(session["endpoint"], {"sut_ip": SUT_IP, "generator_ip": GEN_IP, "port": API_PORT})
            self.assertEqual(session["host_receipt_sha256"],
                             {"sut": hashlib.sha256((root / "sut.json").read_bytes()).hexdigest(),
                              "generator": hashlib.sha256((root / "generator.json").read_bytes()).hexdigest()})
            self.assertEqual(session["link_receipt_sha256"],
                             {"target": hashlib.sha256((root / "t.json").read_bytes()).hexdigest(),
                              "generator": hashlib.sha256((root / "p.json").read_bytes()).hexdigest()})
            self.assertNotIn("matched_requests", session)  # no competitive pair claim

    def refused(self, root, probes=None, **over):
        with enter_all(*(probes or sut_probes())):
            with self.assertRaises(ValueError):
                ex.bind_exploratory(bind_args(root, **over))

    def test_every_exploratory_prerequisite_is_mandatory(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            for flag in ("confirm_disposable", "confirm_exploratory",
                         "confirm_exclusive_workload", "confirm_trusted_private_network"):
                with self.subTest(flag=flag):
                    self.refused(root, **{flag: False})
            for over in (dict(trial_id="xyz"), dict(peer="8.8.8.8"), dict(peer="127.0.0.1"),
                         dict(peer=SUT_IP), dict(api_port=80), dict(api_port=True)):
                with self.subTest(over=over):
                    self.refused(root, **over)

    def test_fresh_host_pair_is_mandatory(self):
        now = int(time.time())
        for label, over in (("stale", dict(sut=dict(started_unix=now - 3000, ended_unix=now - 2970),
                                           generator=dict(started_unix=now - 3000, ended_unix=now - 2970))),
                            ("cloned", dict(generator=dict(machine_fingerprint=h.fingerprint(
                                "machine", FRESH_NONCE, t.MACHINE_IDS["sut"])))),
                            ("nonce", dict(generator=dict(nonce="56" * 16))),
                            ("commit", dict(generator=dict(source_commit="7" * 40)))):
            with self.subTest(label), tempfile.TemporaryDirectory() as d:
                self.refused(world(d, **over))

    def test_current_sut_must_pass_live_host_check(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            probes = (patch.object(e, "read_machine_id", return_value=t.MACHINE_IDS["sut"]),
                      patch.object(link, "route"),
                      patch.object(v, "live_host", side_effect=ValueError("current host differs")))
            self.refused(root, probes=probes)

    def test_historical_host_identity_must_match_current_host(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            # The generator's machine id presented as the SUT, and an unknown machine.
            for machine in (t.MACHINE_IDS["generator"], "0" * 32):
                with self.subTest(machine=machine):
                    self.refused(root, probes=sut_probes(machine))
            with self.assertRaises(ValueError):
                e.check_current_host_is_historical(t.historical_host("sut"), "")
            e.check_current_host_is_historical(t.historical_host("sut"), t.MACHINE_IDS["sut"])

    def test_historical_evidence_must_be_one_preserved_campaign(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            tampered = t.historical_host("generator")
            tampered["effective_cpus"] = 16  # bytes no longer hash to the preserved receipt hash
            write_json(root / "hg.json", tampered, indent=2)
            self.refused(root)
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            target, probe = t.failed_link_receipts()
            write_json(root / "p.json", dict(probe, link_session_fingerprint="f" * 64))
            self.refused(root)
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            (root / "t.json").write_text("{not json")
            self.refused(root)

    def test_resource_session_must_bind_this_trial_hosts_and_endpoint(self):
        binding = {"source_commit": "a" * 40, "source_tree": "b" * 40,
                   "host_receipt_sha256": {"sut": "c" * 64, "generator": "d" * 64},
                   "link_receipt_sha256": {"target": "e" * 64, "generator": "f" * 64}}
        endpoint = e.endpoint_binding(SUT_IP, GEN_IP, API_PORT)
        good = t.exploratory_session()
        e.check_resource_session(good, binding, TRIAL, endpoint)
        for key, value in (("exploratory", False), ("trial_id", "b" * 32), ("source_commit", "0" * 40),
                           ("source_tree", "0" * 40), ("competitive_admission", "ESTABLISHED"),
                           ("host_receipt_sha256", {"sut": "c" * 64, "generator": "0" * 64}),
                           ("link_receipt_sha256", {"target": "0" * 64, "generator": "f" * 64}),
                           ("endpoint", e.endpoint_binding(GEN_IP, SUT_IP, API_PORT))):
            with self.subTest(key=key), self.assertRaises(ValueError):
                e.check_resource_session(dict(good, **{key: value}), binding, TRIAL, endpoint)
        with self.assertRaises(ValueError):
            e.check_resource_session(None, binding, TRIAL, endpoint)


class BeforeObservationPublicationTests(unittest.TestCase):
    def test_before_file_is_private_atomic_outside_checkout_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "before.json"
            ex.write_before(path)({"phase": "before"})
            self.assertEqual(json.loads(path.read_text()), {"phase": "before"})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertFalse((Path(d) / "before.json.partial").exists())
            with self.assertRaises(ValueError):
                ex.write_before(path)({"phase": "before"})
        with self.assertRaises(ValueError):
            ex.write_before(Path(v.ROOT) / "before.json")


class ExploratoryCaptureCliTests(unittest.TestCase):
    def setUp(self):
        FakeSampler.instances, FakeSampler.fail_on_stop = [], False

    def run_cli(self, root, probes=None, **over):
        with enter_all(*(probes or sut_probes()), *snapshot_patches()), patch.object(rr, "CAPTURE_SECONDS", 1):
            return ex.main(cli_argv(root, **over))

    def test_actual_snapshot_interface_is_mandatory(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            with enter_all(*sut_probes(), *snapshot_patches()) as _, \
                 patch.object(v.p, "_capture", side_effect=ValueError("no cgroup envelope")), \
                 patch.object(rr, "CAPTURE_SECONDS", 1):
                rc = ex.main(cli_argv(root))
            self.assertEqual(rc, 2)
            self.assertEqual(FakeSampler.instances, [])  # sampler never started without a real before snapshot
            self.assertFalse((root / "before-observation.json").exists())
            row = json.loads((root / "capture.json").read_text())
            self.assertEqual(row["status"], "INCOMPLETE")
            self.assertNotIn("before", row)

    def test_actual_sampler_interface_is_mandatory(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            FakeSampler.fail_on_stop = True
            self.assertEqual(self.run_cli(root), 2)
            row = json.loads((root / "capture.json").read_text())
            self.assertEqual(row["status"], "INCOMPLETE")
            self.assertNotIn("after", row)
        self.assertTrue(issubclass(rr.InventorySampler, __import__("aligned_native").Sampler))

    def test_cli_has_no_way_to_supply_snapshots_or_samples(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for flag in ("--snapshot", "--samples", "--before", "--capture-in", "--after"):
                with self.subTest(flag=flag), contextlib.redirect_stderr(io.StringIO()), \
                     self.assertRaises(SystemExit):
                    ex.build_parser().parse_args(cli_argv(root) + [flag, "x.json"])

    def test_refuses_without_explicit_confirmations_and_records_incomplete(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            argv = [a for a in cli_argv(root) if a != "--confirm-exploratory"]
            with enter_all(*sut_probes(), *snapshot_patches()):
                self.assertEqual(ex.main(argv), 2)
            self.assertEqual(json.loads((root / "capture.json").read_text())["status"], "INCOMPLETE")
            self.assertEqual(FakeSampler.instances, [])

    def test_refuses_output_inside_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            with enter_all(*sut_probes(), *snapshot_patches()):
                self.assertEqual(ex.main(cli_argv(root, **{"--out": Path(v.ROOT) / "x.json"})), 2)
            self.assertFalse((Path(v.ROOT) / "x.json").exists())

    def test_refuses_failed_binding_before_any_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            self.assertEqual(self.run_cli(root, probes=sut_probes(t.MACHINE_IDS["generator"])), 2)
            self.assertEqual(FakeSampler.instances, [])
            self.assertFalse((root / "before-observation.json").exists())


class ExploratoryLifecycleIntegrationTests(unittest.TestCase):
    """SUT capture CLI + generator run/reconcile entry points, real chronology (~15 s)."""

    def test_before_available_during_sampling_capture_finalized_after_workload(self):
        FakeSampler.instances, FakeSampler.fail_on_stop = [], False
        import read_bench  # noqa: F401  (workload body is injected below)
        with tempfile.TemporaryDirectory() as d:
            root = world(d)
            manifest = t.write_trial_files(root)  # simulated envelope / fixture files
            world(d)  # restore preserved link + fresh host receipts overwritten by the helper
            pre = t.valid_fixture_verification_pre(manifest, observed_unix=int(time.time()))
            write_json(root / "verification-pre.json", pre)
            before_path, capture_path = root / "before-observation.json", root / "sut-capture.json"
            outcome = {}
            argv = cli_argv(root, **{"--out": capture_path})

            def host_machine_id():  # each "host" sees only its own machine-id
                name = threading.current_thread().name
                return t.MACHINE_IDS["sut" if name == "sut-host" else "generator"]
            shared = (patch.object(e, "read_machine_id", side_effect=host_machine_id),
                      patch.object(link, "route"), patch.object(v, "live_host"),
                      patch.object(link, "secret", return_value="ab" * 32),
                      patch.object(link, "bind_session", side_effect=lambda args, role: self.pair_identity(root)),
                      patch.object(e, "load_fixture", return_value=manifest),
                      patch.object(rr, "CAPTURE_SECONDS", 15), *snapshot_patches())
            patches = enter_all(*shared)
            patches.__enter__()
            self.addCleanup(patches.__exit__, None, None, None)
            thread = threading.Thread(target=lambda: outcome.update(rc=ex.main(argv)), name="sut-host")
            thread.start()
            deadline = time.monotonic() + 20
            while not before_path.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(before_path.exists(), "before observation never published")
            sampler = FakeSampler.instances[-1]
            self.assertTrue(sampler.running)  # genuine before is available WHILE the sampler is active
            self.assertFalse(capture_path.exists())  # completed capture does not exist yet
            observed = {}

            a = t.args(envelope=str(root / "env.json"), resource_before=str(before_path),
                       fixture_verification_pre=str(root / "verification-pre.json"),
                       historical_sut=str(root / "hs.json"), historical_generator=str(root / "hg.json"),
                       target_receipt=str(root / "t.json"), probe_receipt=str(root / "p.json"),
                       sut=str(root / "sut.json"), generator=str(root / "generator.json"),
                       local=GEN_IP, peer=SUT_IP, port=API_PORT, trial_id=TRIAL)

            def workload_fn(platform, origin, fixture, tenant, rate, seconds, repeat, confirmed,
                            mode="read", output=None, remote_admission=None, **kw):
                observed.update(sampler_running=sampler.running, capture_exists=capture_path.exists(),
                                samples_before_workload=len(sampler.samples))
                start_ms = int(time.time() * 1000)
                while time.time() < (start_ms + 10300) / 1000:
                    time.sleep(0.05)
                binding = remote_admission.validate(origin)
                out = Path(output)
                out.mkdir(mode=0o700, parents=True, exist_ok=True)
                (out / "receipt.json").write_text(json.dumps({
                    "kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": "DIAGNOSTIC_PASS",
                    "ranked_ready": False, "platform": platform, "mode": mode, "rate": rate,
                    "seconds": seconds, "repeat": repeat, "remote_transport": binding,
                    "trials": [{"private_route_rechecked": True,
                                "measurement_window": {"kind": "k6_nominal_arrival_window",
                                                       "start_unix_ms": start_ms,
                                                       "end_unix_ms": start_ms + 10000}}]}))
                return 0

            journal = e.run(a, root / "trial", workload_fn=workload_fn)
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())
            self.assertEqual(outcome["rc"], 0)

            # Chronology: before published while sampling; workload ran under the live sampler.
            self.assertTrue(observed["sampler_running"])
            self.assertFalse(observed["capture_exists"])
            self.assertGreaterEqual(observed["samples_before_workload"], 1)
            self.assertEqual(journal["status"], "WORKLOAD_OBSERVED_REVIEW_REQUIRED")

            # Capture completed only afterwards and carries the same before observation.
            capture = json.loads(capture_path.read_text())
            self.assertEqual(capture["status"], "CAPTURED_REVIEW_REQUIRED")
            self.assertIs(capture["ranked_ready"], False)
            self.assertIs(capture["exploratory"], True)
            self.assertEqual(capture["before"], json.loads(before_path.read_text()))
            self.assertEqual(capture["before"], journal["resource_before"])
            self.assertEqual(capture["before"]["session"]["link_evidence_status"],
                             "FAILED_RECORDED_NOT_A_PASS")
            row = json.loads((root / "trial" / "workload" / "receipt.json").read_text())
            window = row["trials"][0]["measurement_window"]
            self.assertLessEqual(capture["samples"][0]["wall_ms"], window["start_unix_ms"])
            self.assertGreaterEqual(capture["samples"][-1]["wall_ms"], window["end_unix_ms"])
            self.assertGreater(len(capture["samples"]), observed["samples_before_workload"] + 10)

            # Reconciliation binds the same runtime, trial, source, hosts and workload window.
            post = t.valid_fixture_verification_post(manifest, observed_unix=int(time.time()))
            net = root / "net-live.jsonl"
            rows = []
            for host_name, ip in (("sut", SUT_IP), ("generator", GEN_IP)):  # SIMULATED counters
                for i, ts in enumerate(range(window["start_unix_ms"] - 1000, window["end_unix_ms"] + 2000, 1000)):
                    rows.append({"timestamp_ms": ts, "trial_id": TRIAL, "host": host_name, "interface": "eth1",
                                 "private_ip": ip, "rx_bytes": i * 900, "tx_bytes": i * 700, "retransmits": 0})
            net.write_text("".join(json.dumps(r) + "\n" for r in sorted(rows, key=lambda r: r["timestamp_ms"])))
            result = e.reconcile(journal, row, capture, post, net)
            self.assertEqual(result["status"], "EXPLORATORY_OBSERVED_REVIEW_REQUIRED")
            self.assertEqual(result["resource_capture"]["trial_id"], TRIAL)
            self.assertEqual(result["resource_alignment"]["window"], window)
            self.assertGreaterEqual(result["resource_alignment"]["covered_seconds"], 8)
            session = capture["before"]["session"]
            self.assertEqual(session["host_receipt_sha256"], result["binding"]["host_receipt_sha256"])
            self.assertEqual(session["link_receipt_sha256"], result["binding"]["link_receipt_sha256"])
            self.assertEqual(session["source_commit"], result["binding"]["source_commit"])
            self.assertEqual(capture["after"]["runtime_binding"], capture["before"]["runtime_binding"])
            self.assertEqual(result["competitive_link_evidence"]["recorded_status"],
                             "FAILED_RECORDED_NOT_A_PASS")
            self.assertEqual(result["competitive_admission"], "NOT_ESTABLISHED_EXPLORATORY")

            # Any change of trial, session, hosts, runtime or window is refused.
            def refuse(label, cap=None, workload_row=None, journal_=None):
                with self.subTest(label), self.assertRaises(ValueError):
                    e.reconcile(journal_ or journal, workload_row or row, cap or capture, post, net)
            other_trial = copy.deepcopy(capture)
            other_trial["trial_id"] = "b" * 32
            refuse("capture trial", other_trial)
            other_host = copy.deepcopy(capture)
            other_host["after"]["session"]["host_receipt_sha256"]["sut"] = "0" * 64
            refuse("after host receipt", other_host)
            other_runtime = copy.deepcopy(capture)
            other_runtime["after"]["runtime_binding"] = {"compose_delta": {"project": "rbbench-other000000"}}
            refuse("runtime binding", other_runtime)
            other_before = copy.deepcopy(capture)
            other_before["before"]["observed_unix"] -= 1
            refuse("before differs from preflight", other_before)
            wrong_source = copy.deepcopy(journal)
            wrong_source["binding"]["source_commit"] = "0" * 40
            refuse("source", journal_=wrong_source)
            moved = copy.deepcopy(row)
            moved["trials"][0]["measurement_window"] = dict(window, start_unix_ms=window["start_unix_ms"] + 60000,
                                                            end_unix_ms=window["end_unix_ms"] + 60000)
            refuse("window not bracketed", workload_row=moved)

    @staticmethod
    def pair_identity(root):
        sut, sh = link.receipt(root / "sut.json")
        gen, gh = link.receipt(root / "generator.json")
        return link.session_identity(sut, gen, sh, gh)


if __name__ == "__main__":
    unittest.main()
