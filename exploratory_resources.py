#!/usr/bin/env python3
"""Isolated SUT resource capture for the non-ranked exploratory two-host trial.

This is the exploratory counterpart of `remote_resources.py capture`. It reuses
the actual cgroup snapshot, deployment-model, inventory, continuity and
resource-sampling mechanisms through `remote_resources.capture`, but binds the
session with exploratory evidence instead of competitive Link Admission:

* fresh Host Pair Admission (paired, <=900 s-old host receipts, current SUT
  machine/boot identity, exact clean checkout) is mandatory;
* the preserved historical Link Admission receipts are validated as one
  campaign and recorded verbatim; a failed receipt is recorded as
  FAILED_RECORDED_NOT_A_PASS and is never represented as passing;
* this host must be the machine named by the preserved historical SUT receipt
  (boot identity and nonce may differ);
* explicit exploratory authorization, trusted private network and exclusive
  workload confirmations plus RFC1918 endpoints with a checked private route
  are mandatory.

`vps_envelope.session` and `link_admission.reconcile` are not modified or
bypassed for competitive callers; this module never calls them.

The genuine before observation is written atomically to `--before-out` once the
SUT sampler is running, so the Generator can load it (exploratory_trial.py run
--resource-before) while sampling is active. The completed capture is written
to `--out` only after the sampler stops and the after observation is taken.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import exploratory_trial as x
import link_admission as link
import remote_resources as rr
import remote_transport as transport
import vps_envelope as v


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def authorize(args):
    need(args.confirm_exploratory is True and args.confirm_trusted_private_network is True
         and args.confirm_exclusive_workload is True and args.confirm_disposable is True,
         "explicit disposable, exploratory, exclusive and trusted-private-network confirmation required")
    need(isinstance(args.trial_id, str) and x.HEX32.fullmatch(args.trial_id), "invalid trial id")


def bind_exploratory(args):
    """Session binder for the isolated exploratory capture: (SUT receipt, session)."""
    authorize(args)
    local, peer = link.addresses(args.local, args.peer)
    transport.origin_for(local, args.api_port)
    link.route(local, peer, False)
    sut, sh = link.receipt(args.sut)
    generator, gh = link.receipt(args.generator)
    identity = link.session_identity(sut, generator, sh, gh)  # fresh Host Pair Admission
    target, th = link.receipt(args.target_receipt)
    probe, ph = link.receipt(args.probe_receipt)
    hist_sut, hist_sut_hash = link.receipt(args.historical_sut)
    hist_gen, hist_gen_hash = link.receipt(args.historical_generator)
    evidence = x.assess_link_evidence(
        target, probe, preserved=(hist_sut, hist_sut_hash, hist_gen, hist_gen_hash))
    x.check_current_host_is_historical(hist_sut, x.read_machine_id())
    v.live_host(sut)
    return sut, {**identity, "exploratory": True, "trial_id": args.trial_id,
                 "competitive_admission": "NOT_ESTABLISHED_EXPLORATORY",
                 "link_receipt_sha256": {"target": th, "generator": ph},
                 "link_evidence_status": evidence["recorded_status"],
                 "endpoint": x.endpoint_binding(local, peer, args.api_port),
                 "resource_profile_sha256": hashlib.sha256(
                     (v.ROOT / "configs/resource-envelope.json").read_bytes()).hexdigest()}


def write_before(path):
    """Return a callback that publishes the before observation atomically (0600)."""
    target = Path(path).resolve()
    need(not target.is_relative_to(v.ROOT), "before observation must be outside checkout")

    def publish(before):
        need(not target.exists(), "before observation already exists")
        partial = target.with_name(target.name + ".partial")
        v.private_write(partial, json.dumps(before, indent=2, allow_nan=False) + "\n")
        os.replace(partial, target)
    return publish


def capture(args, evidence):
    authorize(args)
    evidence.update(exploratory=True, competitive_admission="NOT_ESTABLISHED_EXPLORATORY",
                    exclusive_workload_confirmed=True)
    rr.capture(args, evidence, bind=bind_exploratory, on_before=write_before(args.before_out))


def build_parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="mode", required=True)
    c = sub.add_parser("capture", allow_abbrev=False)
    for name in ("local", "peer", "sut", "generator", "target-receipt", "probe-receipt",
                 "historical-sut", "historical-generator", "trial-id", "out", "before-out"):
        c.add_argument("--" + name, required=True)
    c.add_argument("--api-port", type=int, required=True,
                   help="private API port of the SUT endpoint (generator --port)")
    c.add_argument("--platform", choices=v.PLATFORMS, required=True)
    for name in ("project", "original", "effective", "binary", "archive"):
        c.add_argument("--" + name)
    c.add_argument("--pid", type=int)
    for flag in ("confirm-disposable", "confirm-exploratory", "confirm-exclusive-workload",
                 "confirm-trusted-private-network"):
        c.add_argument("--" + flag, action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    # vps_envelope.capture treats --port as the native TrailBase listener and
    # forbids it for Docker platforms; the private API port is the same endpoint.
    args.port = args.api_port if args.platform == "trailbase" else None
    evidence = {"kind": "REMOTE_SUT_CAPTURE", "status": "INCOMPLETE", "ranked_ready": False,
                "exploratory": True, "competitive_admission": "NOT_ESTABLISHED_EXPLORATORY"}
    try:
        need(not Path(args.out).resolve().is_relative_to(v.ROOT), "output must be outside checkout")
        capture(args, evidence)
        v.private_write(args.out, json.dumps(evidence, indent=2, allow_nan=False) + "\n")
        return 0
    except (ValueError, OSError, KeyError, TypeError, AttributeError, ArithmeticError,
            subprocess.SubprocessError) as exc:
        evidence.update(status="INCOMPLETE", failure_class=type(exc).__name__)
        try:
            if not Path(args.out).resolve().is_relative_to(v.ROOT):
                v.private_write(args.out, json.dumps(evidence, indent=2, allow_nan=False) + "\n")
        except OSError:
            pass
        print("Exploratory resource evidence incomplete; no admission granted.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
