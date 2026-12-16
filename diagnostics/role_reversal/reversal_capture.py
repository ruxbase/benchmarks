#!/usr/bin/env python3
"""SUT-side resource capture for the role-reversal diagnostic. Never ranked.

Reuses the merged compose-model delta check, cgroup snapshot, inventory sampler
and continuity comparison. It cannot call vps_envelope.capture, which calls
live_host and its official SUT floors; reversal_admission.live_sut replaces only
that check. Run from the checkout root on the SUT with PYTHONPATH set to the
checkout and this directory.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import exploratory_resources as ex
import link_admission as link
import remote_resources as rr
import remote_transport as transport
import reversal_admission as a
import vps_envelope as v

MEMORY_EVENTS = Path("/sys/fs/cgroup/rbbenchbudget.slice/memory.events")


def memory_events():
    rows = dict(line.split() for line in MEMORY_EVENTS.read_text().splitlines())
    return {name: int(rows[name]) for name in ("oom", "oom_kill")}


def bind(args):
    sut_ip, generator_ip = link.addresses(args.local, args.peer)
    transport.origin_for(sut_ip, args.api_port)
    link.route(sut_ip, generator_ip, False)
    binding = a.bind_session(args, "sut")
    model, _ = v.model_read(args.effective)
    a.check_containment(model, sut_ip, args.api_port)
    sut, _ = link.receipt(args.sut)
    return sut, a.resource_session(binding, args.trial_id, sut_ip, generator_ip, args.api_port)


def observe(args, phase):
    v.guard(args.confirm_disposable)
    sut, session = bind(args)
    delta = v.verify_model(args.platform, args.original, args.effective)
    a.need(delta["project"] == args.project, "model project mismatch")
    snapshot = v.p._capture(args.platform, args.project, v.budget())
    v.validate_snapshot(args.platform, snapshot)
    a.live_sut(sut)
    a.need(bind(args)[1] == session, "host evidence changed during the snapshot")
    return {"kind": "VPS_RESOURCE_OBSERVATION", "status": v.STATUS, "ranked_ready": False,
            "platform": args.platform, "phase": phase, "session": session,
            "observed_unix": int(time.time()), "snapshot": snapshot,
            "runtime_binding": {"compose_delta": delta}, "host_exclusivity": "NOT_ESTABLISHED",
            "owner_approval": "REQUIRED", "independent_review": "REQUIRED",
            "competitive_admission": a.COMPETITIVE}


def capture(args, evidence, on_before=None):
    """Fill `evidence` as it goes, so a failed capture still records what it saw."""
    a.need(args.platform == a.SCOPE["platform"], "diagnostic scope is Ruxbase only")
    evidence.update(kind="REMOTE_SUT_CAPTURE", status="INCOMPLETE", ranked_ready=False,
                    classification=a.CLASSIFICATION, competitive_admission=a.COMPETITIVE,
                    platform=args.platform, trial_id=args.trial_id,
                    capture_seconds=rr.CAPTURE_SECONDS, exclusive_workload_confirmed=True)
    before = observe(args, "before")
    events = {"before": memory_events()}
    evidence.update(before=before, memory_events=events)
    sampler = rr.InventorySampler(before["snapshot"])
    try:
        sampler.start()
        if on_before is not None:
            on_before(before)
        print("SUT sampler ready; run the single generator trial now.", flush=True)
        deadline = time.monotonic() + rr.CAPTURE_SECONDS
        while time.monotonic() < deadline:
            a.need(sampler.error is None, "sampling failed")
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    finally:
        sampler.stop()
        evidence.update(samples=sampler.samples, error_class=sampler.error, sampled_inventory={
            "scope": "LOCAL_DOCKER_INVENTORY_ONLY", "checks": sampler.inventory_checks,
            "expected_container_count": before["snapshot"]["service_count"]})
        # Read last, and also when sampling failed: an OOM is often the reason it did.
        evidence.update(memory_events={**events, "after": memory_events()})
    a.need(sampler.error is None, "incomplete sampler")
    rr.validate_sampled_inventory(evidence)
    after = observe(args, "after")
    v.compare(before, after)
    evidence.update(after=after, status="CAPTURED_REVIEW_REQUIRED")


def build_parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("local", "peer", "sut", "generator", "target-receipt", "probe-receipt",
                 "historical-sut", "historical-generator", "trial-id", "project", "original",
                 "effective", "out", "before-out"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--api-port", type=int, required=True)
    p.add_argument("--platform", choices=("ruxbase",), required=True)
    for flag in a.CONFIRMATIONS:
        p.add_argument("--" + flag.replace("_", "-"), action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if Path(args.out).resolve().is_relative_to(v.ROOT):
        print("Output must be outside the checkout.", file=sys.stderr)
        return 2
    evidence = {"kind": "REMOTE_SUT_CAPTURE", "status": "INCOMPLETE", "ranked_ready": False,
                "classification": a.CLASSIFICATION}
    code = 0
    try:
        capture(args, evidence, on_before=ex.write_before(args.before_out))
    except (ValueError, OSError, KeyError, TypeError, AttributeError, ArithmeticError,
            subprocess.SubprocessError) as exc:
        evidence.update(status="INCOMPLETE", failure_class=type(exc).__name__,
                        failure_reason=str(exc) if isinstance(exc, ValueError) else None)
        print("Role-reversal resource evidence incomplete; no admission granted.", file=sys.stderr)
        code = 2
    v.private_write(args.out, json.dumps(evidence, indent=2, allow_nan=False) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
