#!/usr/bin/env python3
"""Bounded non-ranked exploratory two-host diagnostic (owner-authorised proposal).

Isolation contract: this path never produces ranked or competitive results,
never calls the competitive link reconcile as a pass claim, and records any
supplied competitive Link Admission evidence verbatim (including failures).
Fresh Host Pair Admission, private routes, resource envelope, fixture scope,
clock bound, exclusivity and network-observation evidence remain mandatory.
Success additionally requires runtime resource capture aligned to the measured
window (EX-01), independent native persisted-content fixture verification with
authorization evidence (EX-02), network observations finalized after execution
covering the window (EX-03), and historical Link Admission receipts bound to
one preserved two-host campaign (EX-04).
See workloads/EXPLORATORY.md.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import competitive_plan as plan
import fixture_admission
import link_admission as link
import remote_resources as rr
import remote_transport as transport
import vps_envelope as venv

ROOT = Path(__file__).resolve().parent
MODES = ("read", "query", "mixed")
SCENARIO = {"read": "B07", "query": "B03", "mixed": "B02"}
RATES = (100, 250, 500)
ENVELOPE_CPU = 5
ENVELOPE_MEMORY_BYTES = 6442450944  # 6 GiB
HEX32 = re.compile(r"[a-f0-9]{32}")
HEX40 = re.compile(r"[a-f0-9]{40}")
HEX64 = re.compile(r"[a-f0-9]{64}")
PROJECT = re.compile(r"rbbench-[a-z0-9][a-z0-9_-]{1,54}")
# Exact ordinary-authorization probe accounting from seed_ruxbase.probe().
RUXBASE_PROBES = {"ordinary_login": 2, "own_read": 2, "cross_tenant_read_denied": 2,
                  "anonymous_read_denied": 1, "tenant_lists_verified": 2,
                  "anonymous_list_empty": 1, "forbidden_updates_denied_and_verified": 2,
                  "own_update_persisted_and_restored": 1}
NETWORK_KEYS = {"timestamp_ms", "trial_id", "host", "interface", "private_ip"}


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def cohort_for(platform, mode):
    if mode == "mixed":
        return "empty_ack_plus_readback" if platform == "trailbase" else "full_record_update"
    return {"read": "finite_arrival_read", "query": "canonical_query"}[mode]


def check_exploratory_workload(mode, rate, seconds, repeat, *, platform=None, allow_mutations=False):
    need(mode in MODES, "exploratory mode must be read, query or mixed")
    need(platform is None or platform in plan.PLATFORMS, "unknown exploratory platform")
    need(type(rate) is int and rate in RATES, "exploratory rate must be 100, 250 or 500")
    need(type(seconds) is int and seconds == 10, "exploratory stages are fixed 10 seconds")
    need(type(repeat) is int and repeat == 1, "exploratory stages are single-repetition")
    if platform is not None:
        need((platform, SCENARIO[mode]) not in plan.EXCLUSIONS,
             "non-equivalent workload excluded from exploratory execution")
    if mode == "mixed":
        need(allow_mutations is True and platform in ("ruxbase", "supabase", "trailbase"),
             "exploratory mixed requires explicit mutation opt-in and an eligible platform")


def scope(a):
    need(a.platform in plan.PLATFORMS and a.mode in MODES, "invalid exploratory platform or mode")
    need(a.confirm_disposable is True and a.confirm_exploratory is True
         and a.confirm_exclusive_workload is True and a.confirm_trusted_private_network is True,
         "explicit disposable, exploratory, exclusive and trusted-private-network confirmation required")
    need(a.confirm_clock_bound is True, "explicit clock bound confirmation required")
    need(type(a.clock_offset_ms) is int and type(a.clock_uncertainty_ms) is int
         and abs(a.clock_offset_ms) <= 1000 and 1 <= a.clock_uncertainty_ms <= 100,
         "clock bound must be |offset| <= 1000 ms with uncertainty 1..100 ms")
    need(isinstance(a.trial_id, str) and HEX32.fullmatch(a.trial_id), "invalid trial id")
    need((a.mode == "mixed") == (a.allow_mutations is True), "mutation opt-in must match mode")
    check_exploratory_workload(a.mode, a.rate, 10, 1, platform=a.platform,
                               allow_mutations=a.allow_mutations)
    link.addresses(a.local, a.peer)
    transport.origin_for(a.peer, a.port)


def validate_envelope(obj, platform):
    need(isinstance(obj, dict) and set(obj) == {"schema", "platform", "cpu", "memory_bytes", "swap_bytes"},
         "resource envelope attestation scope mismatch")
    need(obj["schema"] == 1 and obj["platform"] == platform, "resource envelope platform mismatch")
    need(type(obj["cpu"]) is int and obj["cpu"] == ENVELOPE_CPU
         and type(obj["memory_bytes"]) is int and obj["memory_bytes"] == ENVELOPE_MEMORY_BYTES
         and type(obj["swap_bytes"]) is int and obj["swap_bytes"] == 0,
         "resource envelope must be exactly 5 CPU / 6 GiB / zero swap")
    return dict(obj)


def _read_regular(path, cap=2 * 1024 * 1024):
    p = Path(path)
    need(p.is_file() and not p.is_symlink(), "regular evidence file required")
    raw = p.read_bytes()
    need(0 < len(raw) <= cap, "evidence file size out of bounds")
    return raw


def load_envelope(path, platform):
    raw = _read_regular(path, 65536)
    return validate_envelope(json.loads(raw), platform), hashlib.sha256(raw).hexdigest()


def _window(window):
    need(isinstance(window, dict) and set(window) == {"kind", "start_unix_ms", "end_unix_ms"}
         and window["kind"] == "k6_nominal_arrival_window"
         and type(window["start_unix_ms"]) is int and window["start_unix_ms"] > 0
         and window["end_unix_ms"] == window["start_unix_ms"] + 10000,
         "measurement window mismatch")
    return window


def validate_network_observation(path, trial_id, window, local, peer):
    """EX-03: finalized post-execution observations covering the measured window.

    Contextual evidence only: latency is never subtracted from percentiles.
    Timestamps are generator-clock epoch ms (SUT sampler applies the declared
    clock offset); both hosts must observe across the whole window.
    """
    _window(window)
    need(isinstance(trial_id, str) and HEX32.fullmatch(trial_id), "invalid trial id")
    raw = _read_regular(path)
    rows = []
    for line in raw.decode().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        need(isinstance(row, dict) and set(row) == NETWORK_KEYS,
             "network observation row shape mismatch")
        need(type(row["timestamp_ms"]) is int and row["timestamp_ms"] >= 0
             and row["trial_id"] == trial_id
             and row["host"] in ("sut", "generator")
             and isinstance(row["interface"], str) and row["interface"] not in ("", "lo")
             and row["private_ip"] == (peer if row["host"] == "sut" else local),
             "network observation identity mismatch")
        rows.append(row)
    need(rows, "network observation must not be empty")
    hosts = {}
    for host in ("sut", "generator"):
        stamps = [r["timestamp_ms"] for r in rows if r["host"] == host]
        need(stamps, f"network observation missing {host} host")
        need(stamps == sorted(stamps), "network observation timestamps out of order")
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        need(stamps[0] <= window["start_unix_ms"] and stamps[-1] >= window["end_unix_ms"]
             and (not gaps or max(gaps) <= 3000),
             "network observation does not cover measured window")
        hosts[host] = {"lines": len(stamps), "first_timestamp_ms": stamps[0],
                       "last_timestamp_ms": stamps[-1],
                       "max_gap_ms": max(gaps, default=0)}
    return {"sha256": hashlib.sha256(raw).hexdigest(), "lines": len(rows), "bytes": len(raw),
            "context_only": True, "latency_subtracted": False, "trial_id": trial_id,
            "hosts": hosts, "window": dict(window)}


def _verified_rows_total(value, manifest):
    need(isinstance(value, dict) and set(value) == set(fixture_admission.COUNTS),
         "verified rows scope mismatch")
    total = 0
    for table, count in fixture_admission.COUNTS.items():
        row = value[table]
        rows = row.get("rows") if isinstance(row, dict) else row
        need(type(rows) is int and rows == count, "verified rows count mismatch")
        total += rows
    need(total == manifest["total_rows"] == 200700, "verified rows total mismatch")
    return total


def _authorization_evidence(obj):
    if obj.get("probes") == RUXBASE_PROBES:
        return True
    for src in (obj, obj.get("gateway_probes")):
        if isinstance(src, dict) and src.get("ordinary_logins") == 2 \
                and type(src.get("foreign_reads_denied")) is int and src["foreign_reads_denied"] >= 1 \
                and type(src.get("anonymous_reads_denied", src.get("anonymous_denied"))) is int \
                and src.get("anonymous_reads_denied", src.get("anonymous_denied")) >= 1 \
                and type(src.get("positive_reads", src.get("owner_reads"))) is int \
                and src.get("positive_reads", src.get("owner_reads")) >= 1:
            return True
    return False


def validate_fixture_verification(obj, manifest, platform, trial_id):
    """EX-02: existing SUT seed/scan evidence, bound to manifest/platform/trial/deployment."""
    fixture_admission.scope(manifest)
    need(isinstance(obj, dict) and obj.get("platform") == platform
         and obj.get("status") == "DIAGNOSTIC_PASS" and obj.get("ranked_ready") is False
         and obj.get("trial_id") == trial_id
         and obj.get("fixture") == manifest
         and obj.get("native_fixture_content_verified") is True
         and obj.get("persisted_before") == manifest["tables"]
         and obj.get("persisted_after") == manifest["tables"],
         "persisted fixture verification mismatch")
    deployment = obj.get("deployment_id") or obj.get("project")
    need(isinstance(deployment, str) and PROJECT.fullmatch(deployment),
         "fixture verification deployment identity mismatch")
    total = _verified_rows_total(obj.get("verified_rows"), manifest)
    need(_authorization_evidence(obj), "fixture authorization evidence required")
    return {"platform": platform, "trial_id": trial_id, "deployment_identity": deployment,
            "verified_rows": total, "native_fixture_content_verified": True}


def load_fixture_verification(path, manifest, platform, trial_id):
    raw = _read_regular(path)
    info = validate_fixture_verification(json.loads(raw), manifest, platform, trial_id)
    return info, hashlib.sha256(raw).hexdigest()


def validate_resource_capture(obj, platform, trial_id):
    """EX-01: runtime capture from existing SUT components, validated offline.

    Snapshots are the platform/native envelope captures validated by
    vps_envelope.compare/validate_snapshot; samples are aligned_native sampler
    rows. A manual envelope declaration alone never satisfies this.
    """
    need(isinstance(obj, dict) and obj.get("kind") == "REMOTE_SUT_CAPTURE"
         and obj.get("status") == "CAPTURED_REVIEW_REQUIRED"
         and obj.get("ranked_ready") is False and obj.get("error_class") is None
         and obj.get("platform") == platform and obj.get("trial_id") == trial_id
         and obj.get("capture_seconds") == rr.CAPTURE_SECONDS
         and isinstance(obj.get("before"), dict) and isinstance(obj.get("after"), dict)
         and obj["before"].get("platform") == platform == obj["after"].get("platform")
         and isinstance(obj.get("samples"), list) and len(obj["samples"]) >= 45,
         "resource capture scope mismatch")
    venv.compare(obj["before"], obj["after"])  # effective cgroup limits, continuity, exclusivity fields
    rr.validate_sampled_inventory(obj)  # no unassigned containers during sampling
    canonical = hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return dict(obj), canonical


def load_resource_capture(path, platform, trial_id):
    raw = _read_regular(path)
    validated, _ = validate_resource_capture(json.loads(raw), platform, trial_id)
    return validated, hashlib.sha256(raw).hexdigest()


def validate_resource_alignment(capture, window, offset_ms, uncertainty_ms):
    """EX-01: align SUT samples to the measured workload window (existing align())."""
    _window(window)
    samples = capture["samples"]
    before, after = capture["before"], capture["after"]
    need(45 <= len(samples) <= 70
         and 55000 <= samples[-1]["wall_ms"] - samples[0]["wall_ms"] <= 65000
         and before["observed_unix"] * 1000 <= samples[0]["wall_ms"]
         and samples[-1]["wall_ms"] < (after["observed_unix"] + 1) * 1000,
         "resource capture window not bracketed")
    result = rr.align(samples, window, offset_ms, uncertainty_ms)
    need(result["covered_seconds"] >= 8, "resource alignment coverage insufficient")
    return {"covered_seconds": result["covered_seconds"],
            "cpu_mean_cores": result.get("cpu_mean_cores"),
            "samples": len(samples), "window": dict(window),
            "clock_offset_ms": offset_ms, "clock_uncertainty_ms": uncertainty_ms}


def _fixture_hash(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_fixture_manifest(manifest):
    fixture_admission.scope(manifest)
    return _fixture_hash(manifest)


def load_fixture(dataset):
    manifest = fixture_admission.fixture(dataset)
    validate_fixture_manifest(manifest)
    return manifest


HISTORICAL_FIELDS = ("execution", "host_pair_verified", "source_commit", "source_tree",
                     "host_receipt_sha256", "nonce", "profile_sha256")


def assess_link_evidence(target, probe):
    """EX-04: bind both receipts to one preserved campaign on two distinct hosts.

    Historical receipts predate the exploratory trial: their session nonce and
    source commit are recorded, never required to equal the fresh exploratory
    session. Unrelated/mismatched/malformed combinations are rejected.
    """
    rec = {}
    for label, row, mode in (("target", target, "serve"), ("probe", probe, "probe")):
        need(isinstance(row, dict) and row.get("kind") == "PRIVATE_LINK_GENERATOR_DIAGNOSTIC"
             and row.get("mode") == mode and row.get("ranked_ready") is False
             and row.get("profile_sha256") == link.profile_hash()
             and row.get("execution") == "OPERATOR_PRIVATE_LINK"
             and row.get("host_pair_verified") is True
             and isinstance(row.get("link_session_fingerprint"), str)
             and HEX64.fullmatch(row["link_session_fingerprint"]),
             "link evidence receipt shape mismatch")
        need(isinstance(row.get("source_commit"), str) and HEX40.fullmatch(row["source_commit"])
             and isinstance(row.get("source_tree"), str) and HEX40.fullmatch(row["source_tree"])
             and isinstance(row.get("nonce"), str) and HEX32.fullmatch(row["nonce"]),
             "historical link session identity mismatch")
        hosts = row.get("host_receipt_sha256")
        need(isinstance(hosts, dict) and set(hosts) == {"sut", "generator"}
             and all(isinstance(v, str) and HEX64.fullmatch(v) for v in hosts.values())
             and hosts["sut"] != hosts["generator"],
             "historical host evidence mismatch")
        start, end = row.get("started_unix"), row.get("ended_unix")
        need(type(start) is int and type(end) is int and 0 < end - start <= 155,
             "historical link window mismatch")
        rec[label] = {"kind": row["kind"], "mode": mode, "status": row.get("status"),
                      "link_session_fingerprint": row["link_session_fingerprint"],
                      "started_unix": start, "ended_unix": end}
    need(all(target[k] == probe[k] for k in HISTORICAL_FIELDS)
         and target["link_session_fingerprint"] == probe["link_session_fingerprint"],
         "historical link campaign mismatch")
    need(target["started_unix"] - 2 <= probe["started_unix"]
         and probe["ended_unix"] <= target["ended_unix"] + 2,
         "historical link windows not aligned")
    passed = all(row.get("status") == "PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED" for row in (target, probe))
    rec["recorded_status"] = "PASSED_RECORDED_NOT_CLAIMED" if passed else "FAILED_RECORDED_NOT_A_PASS"
    rec["historical_session"] = {k: target[k] for k in HISTORICAL_FIELDS}
    rec["historical_session"]["link_session_fingerprint"] = target["link_session_fingerprint"]
    rec["ranked_ready"] = False
    return rec


class ExploratoryAdmission(transport.Admission):
    """Host-pair-bound exploratory admission. Deliberately does NOT call
    link.reconcile: competitive Link Admission is recorded, never claimed."""
    exploratory = True

    def validate(self, origin):
        need(origin == self.origin, "private origin differs from explicit exploratory peer")
        session = link.bind_session(self.args, "generator")
        link.route(self.local, self.peer, False)
        target, th = link.receipt(self.args.target_receipt)
        probe, ph = link.receipt(self.args.probe_receipt)
        evidence = assess_link_evidence(target, probe)
        evidence["target"]["receipt_sha256"] = th
        evidence["probe"]["receipt_sha256"] = ph
        key = link.secret(self.args.key_file)
        fingerprint = transport.link_fingerprint(key, session["nonce"], self.local, self.peer)
        return {"kind": "EXPLORATORY_REMOTE_TRANSPORT_DIAGNOSTIC", "ranked_ready": False,
                "exploratory": True, "source_commit": session["source_commit"],
                "source_tree": session["source_tree"],
                "host_receipt_sha256": session["host_receipt_sha256"],
                "exploratory_session_fingerprint": fingerprint,
                "competitive_link_evidence": evidence, "route_checked": True,
                "peer_port": self.args.port, "transport": "operator_trusted_private_http",
                "application_endpoint_identity": "NOT_ATTESTED",
                "competitive_admission": "NOT_ESTABLISHED_EXPLORATORY",
                "trial_id": self.trial_id}


def validate_workload_receipt(row, platform, mode, rate, binding):
    need(isinstance(row, dict) and row.get("kind") == "PRIVATE_REMOTE_" + mode.upper() + "_DIAGNOSTIC"
         and row.get("status") == "DIAGNOSTIC_PASS" and row.get("ranked_ready") is False
         and row.get("platform") == platform and row.get("mode") == mode
         and (row.get("rate"), row.get("seconds"), row.get("repeat")) == (rate, 10, 1)
         and row.get("remote_transport") == binding
         and isinstance(row.get("trials"), list) and len(row["trials"]) == 1
         and row["trials"][0].get("private_route_rechecked") is True,
         "exploratory workload receipt contract mismatch")
    _window(row["trials"][0].get("measurement_window"))


def run(a, out):
    scope(a)
    out = Path(out).resolve()
    need(not out.is_relative_to(ROOT), "private output outside checkout required")
    envelope, envelope_sha = load_envelope(a.envelope, a.platform)
    capture, capture_sha = load_resource_capture(a.resource_capture, a.platform, a.trial_id)
    manifest = load_fixture(a.dataset)  # fixture_admission.fixture enforces medium/seed-42 scope
    fixture_sha = _fixture_hash(manifest)
    verification, verification_sha = load_fixture_verification(
        a.fixture_verification, manifest, a.platform, a.trial_id)
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    receipt = {"kind": "EXPLORATORY_TRIAL", "status": "INCOMPLETE", "ranked_ready": False,
               "exploratory": True, "competitive_admission": "NOT_ESTABLISHED_EXPLORATORY",
               "actual_competitive_workloads": 0, "platform": a.platform, "mode": a.mode,
               "scenario": SCENARIO[a.mode], "cohort": cohort_for(a.platform, a.mode),
               "rate": a.rate, "seconds": 10, "repeat": 1, "trial_id": a.trial_id,
               "fixture": manifest, "fixture_sha256": fixture_sha,
               "resource_envelope": envelope, "resource_envelope_sha256": envelope_sha,
               "resource_capture": {"sha256": capture_sha, "platform": a.platform,
                                    "trial_id": a.trial_id},
               "fixture_verification": {**verification, "sha256": verification_sha},
               "exclusive_workload_confirmed": True,
               "network_observation": {"status": "PENDING_FINALIZATION", "context_only": True,
                                       "latency_subtracted": False},
               "clock": {"offset_ms": a.clock_offset_ms, "uncertainty_ms": a.clock_uncertainty_ms,
                         "bound_confirmed": True}}
    def save():
        (out / "exploratory-receipt.json").write_text(
            json.dumps(receipt, indent=2, allow_nan=False) + "\n")
    try:
        admission = ExploratoryAdmission(a)
        binding = admission.validate(admission.origin)
        session = capture["before"].get("session") or {}
        need(session.get("source_commit") == binding["source_commit"]
             and session.get("source_tree") == binding["source_tree"],
             "resource capture session mismatch")
        receipt.update(binding=binding,
                       competitive_link_evidence=binding["competitive_link_evidence"],
                       status="STARTED")
        save()
        import read_bench
        rc = read_bench.run(a.platform, admission.origin, a.dataset, 0, a.rate, 10, 1, True,
                            mode=a.mode, output=str(out / "workload"), remote_admission=admission)
        receipt["workload_exit_code"] = rc
        row = None
        receipt_path = out / "workload" / "receipt.json"
        if receipt_path.is_file() and not receipt_path.is_symlink():
            raw = receipt_path.read_bytes()
            receipt["workload_sha256"] = hashlib.sha256(raw).hexdigest()
            row = json.loads(raw)
        if rc == 0 and row is not None:
            validate_workload_receipt(row, a.platform, a.mode, a.rate, binding)
            window = row["trials"][0]["measurement_window"]
            receipt["resource_alignment"] = validate_resource_alignment(
                capture, window, a.clock_offset_ms, a.clock_uncertainty_ms)
            receipt["network_observation"] = validate_network_observation(
                a.network_observation, a.trial_id, window, a.local, a.peer)
            need(admission.validate(admission.origin) == binding, "exploratory admission changed")
            receipt["status"] = "EXPLORATORY_OBSERVED_REVIEW_REQUIRED"
        else:
            receipt["status"] = "FAILED_RECORDED"
            if row is not None:
                receipt["workload_status"] = row.get("status")
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        receipt.update(status="FAILED_RECORDED", failure_class=type(exc).__name__)
    save()
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    a = sub.add_parser("run")
    for name in ("local", "peer", "port", "sut", "generator", "target-receipt", "probe-receipt",
                 "key-file", "dataset", "envelope", "resource-capture", "fixture-verification",
                 "network-observation", "trial-id", "out"):
        a.add_argument("--" + name, required=True)
    a.add_argument("--platform", choices=list(plan.PLATFORMS), required=True)
    a.add_argument("--mode", choices=list(MODES), required=True)
    a.add_argument("--rate", type=int, choices=list(RATES), required=True)
    a.add_argument("--clock-offset-ms", type=int, required=True)
    a.add_argument("--clock-uncertainty-ms", type=int, required=True)
    a.add_argument("--allow-mutations", action="store_true")
    for flag in ("confirm-disposable", "confirm-exploratory", "confirm-exclusive-workload",
                 "confirm-trusted-private-network", "confirm-clock-bound"):
        a.add_argument("--" + flag, action="store_true")
    a.set_defaults(hosted=False, seconds=10, repeat=1)
    args = p.parse_args()
    try:
        result = run(args, args.out)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        print("Exploratory trial refused; no ranked result produced.", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["status"] == "EXPLORATORY_OBSERVED_REVIEW_REQUIRED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
