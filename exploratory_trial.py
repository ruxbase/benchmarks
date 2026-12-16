#!/usr/bin/env python3
"""Bounded non-ranked exploratory two-host diagnostic (owner-authorised proposal).

Isolation contract: this path never produces ranked or competitive results,
never calls the competitive link reconcile as a pass claim, and records any
supplied competitive Link Admission evidence verbatim (including failures).
Fresh Host Pair Admission, private routes, resource envelope, fixture scope,
clock bound, exclusivity and network-observation evidence remain mandatory.
Execution is two-phase, mirroring campaign_trial.py: `run` performs only
pre-execution admission/pre-verification and the workload (ending at
WORKLOAD_OBSERVED), with resource/network sampling concurrent on the hosts;
`reconcile` then finalizes completed captures and post-trial evidence.
Success additionally requires runtime resource capture aligned to the measured
window (EX-01), independent native persisted-content fixture verification with
authorization evidence (EX-02), network observations finalized after execution
covering the window (EX-03), and historical Link Admission receipts bound to
one preserved two-host campaign (EX-04).
See workloads/EXPLORATORY.md.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import competitive_plan as plan
import copy
import fixture_admission
import host_admission as host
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
LINK_PASSED = "PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED"
LINK_WINDOW_CAP_SECONDS = 155
HEX32 = re.compile(r"[a-f0-9]{32}")
HEX40 = re.compile(r"[a-f0-9]{40}")
HEX64 = re.compile(r"[a-f0-9]{64}")
PROJECT = re.compile(r"rbbench-[a-z0-9][a-z0-9_-]{1,54}")
# Exact ordinary-authorization probe accounting from seed_ruxbase.probe().
RUXBASE_PROBES = {"ordinary_login": 2, "own_read": 2, "cross_tenant_read_denied": 2,
                  "anonymous_read_denied": 1, "tenant_lists_verified": 2,
                  "anonymous_list_empty": 1, "forbidden_updates_denied_and_verified": 2,
                  "own_update_persisted_and_restored": 1}
NETWORK_KEYS = {"timestamp_ms", "trial_id", "host", "interface", "private_ip",
                "rx_bytes", "tx_bytes"}
NETWORK_OPTIONAL = {"retransmits", "probe_ms"}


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
    """EX-03: finalized post-execution counter observations covering the window.

    Rows carry actual interface counter measurements (rx/tx bytes, optional
    monotonic retransmits / probe latency), not timestamp metadata alone.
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
        need(isinstance(row, dict) and NETWORK_KEYS <= set(row) <= NETWORK_KEYS | NETWORK_OPTIONAL,
             "network observation row shape mismatch")
        probe = row.get("probe_ms")
        need(type(row["timestamp_ms"]) is int and row["timestamp_ms"] >= 0
             and row["trial_id"] == trial_id
             and row["host"] in ("sut", "generator")
             and isinstance(row["interface"], str) and row["interface"] not in ("", "lo")
             and row["private_ip"] == (peer if row["host"] == "sut" else local)
             and type(row["rx_bytes"]) is int and row["rx_bytes"] >= 0
             and type(row["tx_bytes"]) is int and row["tx_bytes"] >= 0
             and (probe is None or (type(probe) in (int, float) and probe >= 0)),
             "network observation identity mismatch")
        retrans = row.get("retransmits")
        need(retrans is None or (type(retrans) is int and retrans >= 0),
             "network observation retransmit counter mismatch")
        rows.append(row)
    need(rows, "network observation must not be empty")
    hosts = {}
    for host in ("sut", "generator"):
        mine = [r for r in rows if r["host"] == host]
        stamps = [r["timestamp_ms"] for r in mine]
        need(stamps, f"network observation missing {host} host")
        need(stamps == sorted(stamps), "network observation timestamps out of order")
        for field in ("rx_bytes", "tx_bytes", "retransmits"):
            values = [r[field] for r in mine if field in r]
            need(values == sorted(values), f"network {field} counter reset")
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        need(stamps[0] <= window["start_unix_ms"] and stamps[-1] >= window["end_unix_ms"]
             and (not gaps or max(gaps) <= 3000),
             "network observation does not cover measured window")
        hosts[host] = {"lines": len(stamps), "first_timestamp_ms": stamps[0],
                       "last_timestamp_ms": stamps[-1], "max_gap_ms": max(gaps, default=0),
                       "rx_bytes_delta": mine[-1]["rx_bytes"] - mine[0]["rx_bytes"],
                       "tx_bytes_delta": mine[-1]["tx_bytes"] - mine[0]["tx_bytes"]}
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


def _fixture_common(obj, manifest, platform, trial_id, *, phase):
    fixture_admission.scope(manifest)
    persisted = obj.get("persisted_before") == manifest["tables"] if isinstance(obj, dict) else False
    if phase == "post":
        persisted = persisted and obj.get("persisted_after") == manifest["tables"]
    elif isinstance(obj, dict) and "persisted_after" in obj:
        # A seed receipt used pre-trial may carry its post-seed scan, but it
        # must already match the manifest; an empty/absent claim is rejected.
        persisted = persisted and obj.get("persisted_after") == manifest["tables"]
    need(isinstance(obj, dict) and obj.get("platform") == platform
         and obj.get("status") == "DIAGNOSTIC_PASS" and obj.get("ranked_ready") is False
         and obj.get("trial_id") == trial_id
         and obj.get("fixture") == manifest
         and obj.get("native_fixture_content_verified") is True
         and type(obj.get("observed_unix")) is int and obj["observed_unix"] > 0
         and persisted,
         f"persisted fixture verification ({phase}) mismatch")
    deployment = obj.get("deployment_id") or obj.get("project")
    need(isinstance(deployment, str) and PROJECT.fullmatch(deployment),
         "fixture verification deployment identity mismatch")
    total = _verified_rows_total(obj.get("verified_rows"), manifest)
    return deployment, total


def validate_fixture_verification_pre(obj, manifest, platform, trial_id):
    """EX-02 pre-trial: persisted-before evidence + authorization, observed pre-trial."""
    deployment, total = _fixture_common(obj, manifest, platform, trial_id, phase="pre")
    need(_authorization_evidence(obj), "fixture authorization evidence required")
    return {"platform": platform, "trial_id": trial_id, "deployment_identity": deployment,
            "verified_rows": total, "native_fixture_content_verified": True,
            "observed_unix": obj["observed_unix"], "phase": "pre"}


def validate_fixture_verification_post(obj, manifest, platform, trial_id):
    """EX-02 post-trial: independent persisted-after evidence from a post scan."""
    deployment, total = _fixture_common(obj, manifest, platform, trial_id, phase="post")
    if any(k in obj for k in ("probes", "ordinary_logins", "gateway_probes")):
        need(_authorization_evidence(obj), "fixture authorization evidence mismatch")
    return {"platform": platform, "trial_id": trial_id, "deployment_identity": deployment,
            "verified_rows": total, "native_fixture_content_verified": True,
            "observed_unix": obj["observed_unix"], "phase": "post"}


# Backwards-compatible name for the post-trial validator.
validate_fixture_verification = validate_fixture_verification_post


def validate_fixture_temporal(pre, post, window, offset_ms, uncertainty_ms):
    """Pre must be observed before the window, post after it (1 s truncation slack)."""
    _window(window)
    need(type(offset_ms) is int and type(uncertainty_ms) is int, "invalid clock bound")
    slack = 1000 + uncertainty_ms
    pre_ms = pre["observed_unix"] * 1000 - offset_ms
    post_ms = post["observed_unix"] * 1000 - offset_ms
    need(pre_ms <= window["start_unix_ms"] + slack, "pre-trial fixture verification is not pre-trial")
    need(post_ms >= window["end_unix_ms"] - slack, "post-trial fixture verification is pre-generated")
    need(post["observed_unix"] > pre["observed_unix"], "post-trial fixture verification is not independent")


def load_fixture_verification(path, manifest, platform, trial_id, phase="post"):
    raw = _read_regular(path)
    obj = json.loads(raw)
    validate = validate_fixture_verification_pre if phase == "pre" else validate_fixture_verification_post
    info = validate(obj, manifest, platform, trial_id)
    return obj, {**info, "sha256": hashlib.sha256(raw).hexdigest()}


def validate_resource_before(obj, platform):
    """EX-01 pre-execution: only the genuine before observation may be loaded pre-trial."""
    need(isinstance(obj, dict) and obj.get("kind") == "VPS_RESOURCE_OBSERVATION"
         and obj.get("status") == venv.STATUS and obj.get("ranked_ready") is False
         and obj.get("phase") == "before" and obj.get("platform") == platform
         and type(obj.get("observed_unix")) is int and obj["observed_unix"] > 0
         and isinstance(obj.get("session"), dict)
         and isinstance(obj.get("snapshot"), dict),
         "resource before observation mismatch")
    venv.validate_snapshot(platform, obj["snapshot"])
    return dict(obj), hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load_resource_before(path, platform):
    raw = _read_regular(path)
    validated, _ = validate_resource_before(json.loads(raw), platform)
    return validated, hashlib.sha256(raw).hexdigest()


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
         and type(obj.get("capture_seconds")) is int and obj["capture_seconds"] >= 10
         and isinstance(obj.get("before"), dict) and isinstance(obj.get("after"), dict)
         and obj["before"].get("platform") == platform == obj["after"].get("platform")
         and isinstance(obj.get("samples"), list) and len(obj["samples"]) >= 10,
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
    """EX-01: align SUT samples (SUT clock) to the measured window via existing align()."""
    _window(window)
    samples = capture["samples"]
    before, after = capture["before"], capture["after"]
    shifted_start = window["start_unix_ms"] + offset_ms
    shifted_end = window["end_unix_ms"] + offset_ms
    need(len(samples) >= 10
         and before["observed_unix"] * 1000 <= samples[0]["wall_ms"]
         and samples[-1]["wall_ms"] < (after["observed_unix"] + 1) * 1000
         and samples[0]["wall_ms"] <= shifted_start
         and samples[-1]["wall_ms"] >= shifted_end,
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


def assess_link_evidence(target, probe, preserved=None):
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
        # link_admission.main records ended_unix only on success. A non-passing
        # receipt may lack it; it is never filled in, and is checked if present.
        start, end = row.get("started_unix"), row.get("ended_unix")
        has_end = "ended_unix" in row
        need(type(start) is int
             and (has_end or row.get("status") != LINK_PASSED)
             and (not has_end or (type(end) is int and 0 < end - start <= LINK_WINDOW_CAP_SECONDS)),
             "historical link window mismatch")
        rec[label] = {"kind": row["kind"], "mode": mode, "status": row.get("status"),
                      "link_session_fingerprint": row["link_session_fingerprint"],
                      "started_unix": start, "ended_unix": end}
    need(all(target[k] == probe[k] for k in HISTORICAL_FIELDS)
         and target["link_session_fingerprint"] == probe["link_session_fingerprint"],
         "historical link campaign mismatch")
    # A probe without an end contributes its start; a serve window without one
    # is bounded by the cap.
    serve_end = target.get("ended_unix", target["started_unix"] + LINK_WINDOW_CAP_SECONDS)
    need(target["started_unix"] - 2 <= probe["started_unix"]
         and probe.get("ended_unix", probe["started_unix"]) <= serve_end + 2,
         "historical link windows not aligned")
    if preserved is not None:
        sut_row, sut_hash, gen_row, gen_hash = preserved
        hosts = target["host_receipt_sha256"]
        need(sut_hash == hosts["sut"] and gen_hash == hosts["generator"],
             "preserved historical host receipt hash mismatch")
        # A serve receipt without an end is pair-checked at its start, where
        # link_admission bound the session.
        pair = host.pair(sut_row, gen_row, now=target.get("ended_unix", target["started_unix"]))
        need(pair["source_commit"] == target["source_commit"]
             and pair["source_tree"] == target["source_tree"]
             and sut_row.get("nonce") == target["nonce"],
             "preserved historical host pair mismatch")
        rec["historical_hosts"] = {"sut": sut_hash, "generator": gen_hash,
                                   "distinct_machine_identities": True}
    passed = all(row.get("status") == LINK_PASSED for row in (target, probe))
    rec["recorded_status"] = "PASSED_RECORDED_NOT_CLAIMED" if passed else "FAILED_RECORDED_NOT_A_PASS"
    rec["historical_session"] = {k: target[k] for k in HISTORICAL_FIELDS}
    rec["historical_session"]["link_session_fingerprint"] = target["link_session_fingerprint"]
    rec["ranked_ready"] = False
    return rec


def read_machine_id():
    return Path("/etc/machine-id").read_text().strip()


def check_current_host_is_historical(hist_row, machine_id):
    """EX-04: this host is the machine named by its preserved historical host receipt.

    Machine fingerprints are nonce-salted, so the historical fingerprint is
    recomputed with the historical nonce. Boot identity and nonce are
    deliberately NOT compared: a fresh session may reboot and use a new nonce.
    """
    need(isinstance(hist_row, dict) and isinstance(machine_id, str) and machine_id
         and isinstance(hist_row.get("nonce"), str) and HEX32.fullmatch(hist_row["nonce"])
         and isinstance(hist_row.get("machine_fingerprint"), str),
         "historical host identity unavailable")
    need(hmac.compare_digest(host.fingerprint("machine", hist_row["nonce"], machine_id),
                             hist_row["machine_fingerprint"]),
         "current host is not the preserved historical host")


def endpoint_binding(sut_ip, generator_ip, port):
    return {"sut_ip": sut_ip, "generator_ip": generator_ip, "port": port}


def check_resource_session(session, binding, trial_id, endpoint):
    """Resource observations must carry the exploratory session of THIS trial."""
    need(isinstance(session, dict) and session.get("exploratory") is True
         and session.get("competitive_admission") == "NOT_ESTABLISHED_EXPLORATORY"
         and session.get("trial_id") == trial_id
         and session.get("source_commit") == binding["source_commit"]
         and session.get("source_tree") == binding["source_tree"]
         and session.get("host_receipt_sha256") == binding["host_receipt_sha256"]
         and session.get("link_receipt_sha256") == binding["link_receipt_sha256"]
         and session.get("endpoint") == endpoint,
         "resource session does not bind this exploratory trial")


def check_runtime_deployment(platform, capture, deployment):
    """EX-02: on Docker, the verified fixture's deployment is the captured compose project."""
    if platform not in venv.p.PLATFORMS:  # native TrailBase has no compose project
        return
    delta = (capture["before"].get("runtime_binding") or {}).get("compose_delta")
    need(isinstance(delta, dict) and delta.get("project") == deployment,
         "fixture deployment differs from captured runtime")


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
        hist_sut, hist_sut_hash = link.receipt(self.args.historical_sut)
        hist_gen, hist_gen_hash = link.receipt(self.args.historical_generator)
        evidence = assess_link_evidence(
            target, probe, preserved=(hist_sut, hist_sut_hash, hist_gen, hist_gen_hash))
        check_current_host_is_historical(hist_gen, read_machine_id())
        evidence["target"]["receipt_sha256"] = th
        evidence["probe"]["receipt_sha256"] = ph
        key = link.secret(self.args.key_file)
        fingerprint = transport.link_fingerprint(key, session["nonce"], self.local, self.peer)
        return {"kind": "EXPLORATORY_REMOTE_TRANSPORT_DIAGNOSTIC", "ranked_ready": False,
                "exploratory": True, "source_commit": session["source_commit"],
                "source_tree": session["source_tree"],
                "host_receipt_sha256": session["host_receipt_sha256"],
                "link_receipt_sha256": {"target": th, "generator": ph},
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


def run(a, out, workload_fn=None):
    """Pre-execution phase: admission + genuine pre evidence, then the workload.

    Resource/network sampling runs concurrently on the hosts during the
    workload (started before this call, as in remote_resources.capture);
    completed captures and post-trial evidence are loaded only by reconcile().
    Ends at WORKLOAD_OBSERVED_REVIEW_REQUIRED or FAILED_RECORDED (preserved).
    """
    scope(a)
    out = Path(out).resolve()
    need(not out.is_relative_to(ROOT), "private output outside checkout required")
    envelope, envelope_sha = load_envelope(a.envelope, a.platform)
    before, before_sha = load_resource_before(a.resource_before, a.platform)
    manifest = load_fixture(a.dataset)  # fixture_admission.fixture enforces medium/seed-42 scope
    fixture_sha = _fixture_hash(manifest)
    pre_obj, pre_info = load_fixture_verification(
        a.fixture_verification_pre, manifest, a.platform, a.trial_id, phase="pre")
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    receipt = {"kind": "EXPLORATORY_TRIAL", "status": "INCOMPLETE", "ranked_ready": False,
               "exploratory": True, "competitive_admission": "NOT_ESTABLISHED_EXPLORATORY",
               "actual_competitive_workloads": 0, "platform": a.platform, "mode": a.mode,
               "scenario": SCENARIO[a.mode], "cohort": cohort_for(a.platform, a.mode),
               "rate": a.rate, "seconds": 10, "repeat": 1, "trial_id": a.trial_id,
               "local": a.local, "peer": a.peer,
               "fixture": manifest, "fixture_sha256": fixture_sha,
               "resource_envelope": envelope, "resource_envelope_sha256": envelope_sha,
               "resource_before": before, "resource_before_sha256": before_sha,
               "resource_capture": {"status": "PENDING_FINALIZATION"},
               "fixture_verification_pre": pre_info,
               "fixture_verification_post": {"status": "PENDING_FINALIZATION"},
               "exclusive_workload_confirmed": True,
               "network_observation": {"status": "PENDING_FINALIZATION", "context_only": True,
                                       "latency_subtracted": False},
               "workload_file": "workload/receipt.json",
               "clock": {"offset_ms": a.clock_offset_ms, "uncertainty_ms": a.clock_uncertainty_ms,
                         "bound_confirmed": True}}
    def save():
        (out / "exploratory-receipt.json").write_text(
            json.dumps(receipt, indent=2, allow_nan=False) + "\n")
    try:
        admission = ExploratoryAdmission(a)
        binding = admission.validate(admission.origin)
        check_resource_session(before.get("session"), binding, a.trial_id,
                               endpoint_binding(a.peer, a.local, a.port))
        receipt.update(binding=binding,
                       competitive_link_evidence=binding["competitive_link_evidence"],
                       status="STARTED")
        save()
        import read_bench
        runner = workload_fn or read_bench.run
        rc = runner(a.platform, admission.origin, a.dataset, 0, a.rate, 10, 1, True,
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
            receipt["status"] = "WORKLOAD_OBSERVED_REVIEW_REQUIRED"
        else:
            receipt["status"] = "FAILED_RECORDED"
            if row is not None:
                receipt["workload_status"] = row.get("status")
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        receipt.update(status="FAILED_RECORDED", failure_class=type(exc).__name__)
    save()
    return receipt


def reconcile(journal, row, capture, fixture_post, network_path,
              capture_sha256=None, fixture_post_sha256=None):
    """Post-execution phase (mirrors campaign_trial.reconcile).

    Loads only now-finalized evidence: completed resource capture whose
    before-observation is exactly the preflight one, independent post-trial
    fixture verification observed after the window, and network counter
    observations covering the window. Never reports success until all pass.
    Returns an updated journal copy; raises ValueError otherwise.
    """
    journal = copy.deepcopy(journal)
    need(journal.get("kind") == "EXPLORATORY_TRIAL"
         and journal.get("status") == "WORKLOAD_OBSERVED_REVIEW_REQUIRED"
         and journal.get("ranked_ready") is False and journal.get("trial_id")
         and journal.get("workload_sha256") and journal.get("binding"),
         "incomplete or changed exploratory journal")
    platform, trial_id = journal["platform"], journal["trial_id"]
    binding = journal["binding"]
    validate_workload_receipt(row, platform, journal["mode"], journal["rate"], binding)
    window = row["trials"][0]["measurement_window"]
    offset = journal["clock"]["offset_ms"]
    uncertainty = journal["clock"]["uncertainty_ms"]
    manifest = journal["fixture"]
    capture, capture_sha = validate_resource_capture(capture, platform, trial_id)
    need(capture["before"] == journal["resource_before"],
         "resource capture before differs from preflight observation")
    check_resource_session(capture["before"].get("session"), binding, trial_id,
                           endpoint_binding(journal["peer"], journal["local"], binding["peer_port"]))
    check_resource_session(capture["after"].get("session"), binding, trial_id,
                           endpoint_binding(journal["peer"], journal["local"], binding["peer_port"]))
    post_info = validate_fixture_verification_post(fixture_post, manifest, platform, trial_id)
    post_sha = fixture_post_sha256 or hashlib.sha256(
        json.dumps(fixture_post, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    pre_info = journal["fixture_verification_pre"]
    need(post_info["deployment_identity"] == pre_info["deployment_identity"],
         "fixture verification deployment mismatch")
    check_runtime_deployment(platform, capture, pre_info["deployment_identity"])
    validate_fixture_temporal(
        {"observed_unix": pre_info["observed_unix"]},
        {"observed_unix": post_info["observed_unix"]}, window, offset, uncertainty)
    alignment = validate_resource_alignment(capture, window, offset, uncertainty)
    network = validate_network_observation(
        network_path, trial_id, window, journal["local"], journal["peer"])
    journal.update(status="EXPLORATORY_OBSERVED_REVIEW_REQUIRED",
                   resource_capture={"sha256": capture_sha, "platform": platform,
                                     "trial_id": trial_id},
                   fixture_verification_post={**post_info, "sha256": post_sha},
                   resource_alignment=alignment,
                   network_observation=network)
    return journal


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    a = sub.add_parser("run")
    a.add_argument("--port", type=int, required=True)
    for name in ("local", "peer", "sut", "generator", "target-receipt", "probe-receipt",
                 "historical-sut", "historical-generator", "key-file", "dataset", "envelope",
                 "resource-before", "fixture-verification-pre", "trial-id", "out"):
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
    b = sub.add_parser("reconcile")
    for name in ("trial-dir", "resource-capture", "fixture-verification-post",
                 "network-observation"):
        b.add_argument("--" + name, required=True)
    args = p.parse_args()
    if args.action == "run":
        try:
            result = run(args, args.out)
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
            print("Exploratory trial refused; no ranked result produced.", file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0 if result["status"] == "WORKLOAD_OBSERVED_REVIEW_REQUIRED" else 2
    trial_dir = Path(args.trial_dir).resolve()
    journal_path = trial_dir / "exploratory-receipt.json"
    try:
        journal = json.loads(_read_regular(journal_path))
        raw = _read_regular(trial_dir / journal["workload_file"])
        need(hashlib.sha256(raw).hexdigest() == journal["workload_sha256"],
             "workload receipt hash mismatch")
        row = json.loads(raw)
        capture, capture_sha = load_resource_capture(
            args.resource_capture, journal["platform"], journal["trial_id"])
        post_obj, post_info = load_fixture_verification(
            args.fixture_verification_post, journal["fixture"], journal["platform"],
            journal["trial_id"], phase="post")
        result = reconcile(journal, row, capture, post_obj, args.network_observation,
                           capture_sha256=capture_sha, fixture_post_sha256=post_info["sha256"])
        journal_path.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        try:
            journal = json.loads(_read_regular(journal_path))
            journal.update(status="FAILED_RECORDED", reconciliation_failure_class=type(exc).__name__)
            journal_path.write_text(json.dumps(journal, indent=2, allow_nan=False) + "\n")
        except Exception:
            pass
        print("Exploratory reconciliation refused; no success reported.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
