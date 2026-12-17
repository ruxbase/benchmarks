#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN trial runner: admitted plan, k6 subprocess, fail-closed classification.

Reuses read_bench's plan builder, mode extension and summary validators unchanged.
The only local difference is that the admitted LAN origin is carried into the plan
after the loopback-only builder has produced it, as read_bench.run does for
private transports. Every trial writes its own private receipt and a SHA-256
manifest. A missing, unparseable or failing summary is never reported as a pass.
"""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import local_lan_admission as la
import read_bench as rb
from local_lan_sampler import cpu_busy_pct

ROOT = Path(__file__).resolve().parent
K6_SCRIPT = ROOT / "workloads" / "point-read.js"
LOOPBACK_PLACEHOLDER = "http://127.0.0.1:18090"
PURPOSE = "LOCAL_LAN_DIAGNOSTIC_ONLY"
TIMEOUT_MARGIN_SECONDS = 35
MANIFEST_NAME = "SHA256SUMS.json"
MUTATION_STAGE = "MUTATION_UNVERIFIED"
MUTATION_RECEIPT_NAMES = {"write_attempts": "attempted", "valid_writes": "valid", "persisted_writes": "persisted",
                          "restored_writes": "restored", "restore_failures": "restore_failures"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_workload(platform, origin, manifest, mode, rate, seconds, *, sut_address, approved_ports,
                   write_percent=20, owner=0):
    """Admit the LAN origin, then build the read_bench plan for it."""
    admitted = la.admit_origin(origin, sut_address, approved_ports)
    base = rb.plan(platform, LOOPBACK_PLACEHOLDER, manifest, 0, rate, seconds)
    workload = rb.extend_plan(base, mode, write_percent, owner)
    workload["origin"] = admitted["origin"]
    workload["local_lan_profile"] = True
    return workload


def classify(*, exit_code, counts, coverage_ok, stage):
    """Map trial evidence to a status. Only a clean, fully covered, zero-failure trial passes."""
    if stage is not None:
        return "INVALID_EVIDENCE"
    if exit_code != 0:
        return "FAIL"
    if not coverage_ok:
        return "INVALID_EVIDENCE"
    if counts["invalid"] != 0 or counts["dropped"] != 0:
        return "INVALID_EVIDENCE"
    return "DIAGNOSTIC_PASS"


def container_cpu_pct(before, after):
    """CPU percent between two cgroup usage counters. A counter that went backwards is refused."""
    elapsed_usec = (after["t_unix_ms"] - before["t_unix_ms"]) * 1000
    _require(elapsed_usec > 0, "container samples did not advance in time")
    delta = after["usage_usec"] - before["usage_usec"]
    _require(delta >= 0, "container CPU counter reset during the trial")
    return delta / elapsed_usec * 100


def aggregate_sut(samples):
    """Peak CPU busy and per-container peaks from SUT probe samples."""
    _require(samples, "no SUT samples")
    busy = [cpu_busy_pct(a["cpu_ticks"], b["cpu_ticks"]) for a, b in zip(samples, samples[1:])]
    containers = {}
    for sample in samples:
        for name, row in sample["containers"].items():
            peak = containers.setdefault(name, {"cpu_pct_peak": 0.0, "mem_bytes_peak": 0})
            peak["mem_bytes_peak"] = max(peak["mem_bytes_peak"], row["mem_bytes"])
    for before, after in zip(samples, samples[1:]):
        for name, row in after["containers"].items():
            if name in before["containers"]:
                peak = containers[name]
                peak["cpu_pct_peak"] = max(peak["cpu_pct_peak"], container_cpu_pct(
                    before["containers"][name], row))
    return {
        "samples": len(samples),
        "cpu_busy_pct_peak": round(max(busy), 2) if busy else 0.0,
        "containers": containers,
        "process": process_peaks(samples),
        "swap_used_bytes_peak": max(s["swap_total_bytes"] - s["swap_free_bytes"] for s in samples),
    }


CLOCK_TICKS_PER_SECOND = 100


def process_peaks(samples):
    """Native process peaks. CPU percent is ticks / CLOCK_TICKS_PER_SECOND over wall seconds, times 100."""
    observed = [s for s in samples if s.get("process")]
    if not observed:
        return None
    rates = []
    for before, after in zip(observed, observed[1:]):
        elapsed_s = (after["t_unix_ms"] - before["t_unix_ms"]) / 1000
        _require(elapsed_s > 0, "process samples did not advance in time")
        cpu_seconds = (after["process"]["ticks"] - before["process"]["ticks"]) / CLOCK_TICKS_PER_SECOND
        rates.append(cpu_seconds / elapsed_s * 100)
    return {
        "samples": len(observed),
        "cpu_pct_peak": round(max(rates), 2) if rates else None,
        "rss_bytes_peak": max(s["process"]["rss_bytes"] for s in observed),
        "swap_bytes_peak": max(s["process"]["swap_bytes"] for s in observed),
    }


def aggregate_mac(samples):
    """Worst observed Mac Generator headroom values."""
    _require(samples, "no Mac samples")
    return {
        "samples": len(samples),
        "cpu_idle_pct_min": min(s["cpu"]["idle_pct"] for s in samples),
        "compressor_bytes_peak": max(s["memory"]["compressor_bytes"] for s in samples),
        "memory_pressure_free_pct_min": min(s["memory_pressure_free_pct"] for s in samples),
        "swap_used_mb_peak": max(s["swap_used_mb"] for s in samples),
    }


def write_manifest(root):
    """SHA-256 manifest of every file under root, excluding the manifest itself."""
    root = Path(root)
    files = []
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.name != MANIFEST_NAME):
        files.append({"path": path.relative_to(root).as_posix(), "sha256": _sha256(path)})
    manifest = {"algorithm": "sha256", "files": files}
    (root / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def _resource_summary(name, rows):
    return aggregate_sut(rows) if name == "sut" else aggregate_mac(rows)


def _finish(receipt, out, resources):
    receipt["resources"] = resources
    (out / "trial-receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False) + "\n")
    write_manifest(out)
    return receipt


def _summarize_resources(rows):
    """Per-sampler summaries, or the reason the raw samples could not be aggregated."""
    try:
        return {name: _resource_summary(name, data) for name, data in rows.items() if data}, None
    except ValueError as exc:
        return {}, str(exc)


def _evidence_stage(resources, aggregation_error, native_required):
    """First resource-evidence failure, or None when the trial's resource evidence is complete."""
    if aggregation_error is not None:
        return "RESOURCE_AGGREGATION"
    if native_required and (resources.get("sut") or {}).get("process") is None:
        return "NATIVE_PROCESS_MISSING"
    return None


def _validated_result(raw, workload, seconds):
    """read_bench validation of one parsed summary; a mixed trial also has its write accounting checked."""
    start_ms = raw.get("scenario_start_ms")
    _require(type(start_ms) is int and start_ms > 0, "missing scenario start timestamp")
    rb.validate_failures(raw, required=True)
    _require(raw.get("arrival_scheduler") == rb.ARRIVAL_SCHEDULER, "missing finite scheduler evidence")
    return rb.validate_mode(raw, rb.validate_summary(raw, workload["rate"], seconds), workload["mode"], workload)


def _mutation_record(result):
    """Mixed-mode write accounting for the receipt, or None for a mode that writes nothing."""
    counts = result.get("mutation_counts")
    if counts is None:
        return None
    named = {name: counts[key] for key, name in MUTATION_RECEIPT_NAMES.items()}
    return dict(named, verified=result["mutation_verified"])


def _read_summary(out, workload, seconds):
    """Return (evidence, stage, reason). Evidence holds counts and the write record; stage is the first failed check."""
    summary = out / "k6-summary.json"
    try:
        if not summary.is_file():
            return None, "SUMMARY_MISSING", None
        raw = json.loads(summary.read_text())
    except OSError as exc:
        return None, "SUMMARY_UNREADABLE", str(exc)
    except (ValueError, RecursionError):  # nesting past the parser's limit is unparseable, not a crash
        return None, "SUMMARY_PARSE", None
    if not isinstance(raw, dict):
        return None, "SUMMARY_VALIDATION", "summary is not a JSON object"
    try:
        result = _validated_result(raw, workload, seconds)
    except (ValueError, KeyError, TypeError) as exc:
        return None, "SUMMARY_VALIDATION", str(exc)
    evidence = {"counts": result["counts"], "mutation": _mutation_record(result)}
    if evidence["mutation"] is not None and not evidence["mutation"]["verified"]:
        return evidence, MUTATION_STAGE, "write accounting or restoration did not verify"
    return evidence, None, None


def _record_verdict(receipt, evidence, stage, reason, *, exit_code, coverage_ok):
    """Classify a successfully run trial from its summary evidence and record counts and any failure."""
    counts = evidence["counts"] if evidence else None
    status = classify(exit_code=exit_code, counts=counts or {"invalid": 1, "dropped": 1},
                      coverage_ok=coverage_ok, stage=stage)
    receipt.update(status=status, counts=counts)
    if stage is not None:
        receipt["failure_stage"] = stage
    if reason is not None:
        receipt["failure_reason"] = reason


def _attach_mutation(receipt, workload, evidence):
    """A mixed trial always records its write accounting; without a readable summary it is recorded unverified."""
    if workload["mode"] != "mixed":
        return
    receipt["mutation"] = evidence["mutation"] if evidence and evidence["mutation"] else {"verified": False}


def _judge(receipt, out, workload, seconds, *, exit_code, coverage_ok, stage):
    """Settle the trial's status from its summary and attach its write record, whatever the run outcome."""
    evidence, read_stage, reason = _read_summary(out, workload, seconds)
    _attach_mutation(receipt, workload, evidence)
    receipt["exit_code"] = exit_code
    if stage is not None:
        receipt.update(status="INVALID_EVIDENCE", failure_stage=stage)
    elif exit_code != 0:
        receipt["status"] = "FAIL"
    else:
        _record_verdict(receipt, evidence, read_stage, reason, exit_code=exit_code, coverage_ok=coverage_ok)


def execute_trial(*, workload, out_dir, env, samplers, seconds, min_samples, trial_label, admission=None,
                  k6_path=None, native_required=False):
    """Run one trial with samplers around k6. Writes receipt and resource files to a new private directory."""
    out = Path(out_dir)
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    plan_file = out / "plan.json"
    plan_file.write_text(json.dumps(workload, separators=(",", ":")))
    run_env = dict(env, BENCH_READ_PLAN=str(plan_file), BENCH_SUMMARY_PATH=str(out / "k6-summary.json"))
    k6 = k6_path or shutil.which("k6", path=run_env.get("PATH"))
    _require(k6, "k6 not installed")
    receipt = {
        "kind": "LOCAL_LAN_TRIAL", "purpose": PURPOSE, "ranked_ready": False, "label": trial_label,
        "platform": workload["platform"], "mode": workload["mode"], "origin": workload["origin"],
        "origin_kind": workload.get("origin_kind", "LAN"),
        "rate": workload["rate"], "seconds": seconds, "plan_sha256": _sha256(plan_file),
        "admission": admission, "status": "INCOMPLETE",
    }
    for sampler in samplers.values():
        sampler.start()
    exit_code, stage = None, None
    try:
        proc = subprocess.run([k6, "run", "--new-machine-readable-summary=false", "--quiet", str(K6_SCRIPT)],
                              env=run_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=seconds + TIMEOUT_MARGIN_SECONDS, check=False)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        stage = "K6_TIMEOUT"
    except OSError:
        stage = "K6_LAUNCH"
    finally:
        rows = {name: sampler.stop() for name, sampler in samplers.items()}
    coverage_ok = _coverage_ok(samplers, min_samples)
    resources, aggregation_error = _summarize_resources(rows)
    stage = stage or _evidence_stage(resources, aggregation_error, native_required)
    if aggregation_error is not None:
        receipt["failure_reason"] = aggregation_error
    _judge(receipt, out, workload, seconds, exit_code=exit_code, coverage_ok=coverage_ok, stage=stage)
    return _finish(receipt, out, resources)


def _coverage_ok(samplers, min_samples):
    for sampler in samplers.values():
        try:
            sampler.require_window(minimum=min_samples)
        except ValueError:
            return False
    return True
