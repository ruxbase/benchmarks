#!/usr/bin/env python3
"""Bounded non-ranked exploratory two-host diagnostic (owner-authorised proposal).

Isolation contract: this path never produces ranked or competitive results,
never calls the competitive link reconcile as a pass claim, and records any
supplied competitive Link Admission evidence verbatim (including failures).
Fresh Host Pair Admission, private routes, resource envelope, fixture scope,
clock bound, exclusivity and network-observation evidence remain mandatory.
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
import remote_transport as transport

ROOT = Path(__file__).resolve().parent
MODES = ("read", "query", "mixed")
SCENARIO = {"read": "B07", "query": "B03", "mixed": "B02"}
RATES = (100, 250, 500)
ENVELOPE_CPU = 5
ENVELOPE_MEMORY_BYTES = 6442450944  # 6 GiB
HEX32 = re.compile(r"[a-f0-9]{32}")
HEX64 = re.compile(r"[a-f0-9]{64}")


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


def validate_network_observation(path):
    raw = _read_regular(path)
    lines = [line for line in raw.decode().splitlines() if line.strip()]
    need(lines, "network observation must not be empty")
    for line in lines:
        row = json.loads(line)
        need(isinstance(row, dict), "network observation lines must be JSON objects")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "lines": len(lines), "bytes": len(raw)}


def _fixture_hash(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_fixture_manifest(manifest):
    fixture_admission.scope(manifest)
    return _fixture_hash(manifest)


def load_fixture(dataset):
    manifest = fixture_admission.fixture(dataset)
    validate_fixture_manifest(manifest)
    return manifest


def assess_link_evidence(target, probe):
    rec = {}
    for label, row, mode in (("target", target, "serve"), ("probe", probe, "probe")):
        need(isinstance(row, dict) and row.get("kind") == "PRIVATE_LINK_GENERATOR_DIAGNOSTIC"
             and row.get("mode") == mode and row.get("ranked_ready") is False
             and isinstance(row.get("link_session_fingerprint"), str)
             and HEX64.fullmatch(row["link_session_fingerprint"]),
             "link evidence receipt shape mismatch")
        rec[label] = {"kind": row["kind"], "mode": mode, "status": row.get("status"),
                      "link_session_fingerprint": row["link_session_fingerprint"]}
    passed = all(row.get("status") == "PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED" for row in (target, probe))
    rec["recorded_status"] = "PASSED_RECORDED_NOT_CLAIMED" if passed else "FAILED_RECORDED_NOT_A_PASS"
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


def run(a, out):
    scope(a)
    out = Path(out).resolve()
    need(not out.is_relative_to(ROOT), "private output outside checkout required")
    envelope, envelope_sha = load_envelope(a.envelope, a.platform)
    network = validate_network_observation(a.network_observation)
    manifest = load_fixture(a.dataset)  # fixture_admission.fixture enforces medium/seed-42 scope
    fixture_sha = _fixture_hash(manifest)
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    receipt = {"kind": "EXPLORATORY_TRIAL", "status": "INCOMPLETE", "ranked_ready": False,
               "exploratory": True, "competitive_admission": "NOT_ESTABLISHED_EXPLORATORY",
               "actual_competitive_workloads": 0, "platform": a.platform, "mode": a.mode,
               "scenario": SCENARIO[a.mode], "cohort": cohort_for(a.platform, a.mode),
               "rate": a.rate, "seconds": 10, "repeat": 1, "trial_id": a.trial_id,
               "fixture": manifest, "fixture_sha256": fixture_sha,
               "resource_envelope": envelope, "resource_envelope_sha256": envelope_sha,
               "exclusive_workload_confirmed": True,
               "network_observation": network,
               "clock": {"offset_ms": a.clock_offset_ms, "uncertainty_ms": a.clock_uncertainty_ms,
                         "bound_confirmed": True}}
    def save():
        (out / "exploratory-receipt.json").write_text(
            json.dumps(receipt, indent=2, allow_nan=False) + "\n")
    try:
        admission = ExploratoryAdmission(a)
        binding = admission.validate(admission.origin)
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
                 "key-file", "dataset", "envelope", "network-observation", "trial-id", "out"):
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
