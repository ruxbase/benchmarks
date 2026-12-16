#!/usr/bin/env python3
"""Generator side of the role-reversal diagnostic: one authorised run, then reconcile.

The workload and its accounting are read_bench's, unchanged, and the evidence
checks are the merged exploratory validators. Only two things differ: admission
(reversal_admission) and the k6 command, which runs diagnostic-read.js (the
merged point-read.js with the preallocated VUs of the authorised run) and keeps
raw samples. Never ranked. Run from the checkout root on the Generator with
PYTHONPATH set to the checkout and this directory.
"""
import argparse
import copy
import hashlib
import json
import os
import shutil
import subprocess
import types
from pathlib import Path

import exploratory_trial as x
import link_admission as link
import remote_transport as transport
import reversal_admission as a

HERE = Path(__file__).resolve().parent
WRAPPER = HERE / "diagnostic-read.js"
MAX_VUS = 1000
KIND = "ROLE_REVERSAL_DIAGNOSTIC_TRIAL"
OBSERVED = "WORKLOAD_OBSERVED_REVIEW_REQUIRED"
FAILED = "FAILED_RECORDED"
RECEIPT_NAME = "diagnostic-receipt.json"


def k6_argv(argv, base_script, preallocated, out_dir):
    """Rewrite exactly the merged point-read invocation; refuse anything else."""
    a.need(preallocated in (10, 100), "preallocated VUs must be 10 or 100")
    a.need(list(argv[1:]) == ["run", "--new-machine-readable-summary=false", "--quiet", str(base_script)],
           "unexpected k6 invocation; refusing to rewrite")
    return [*argv[:-1], "--out", f"json={out_dir / 'k6-samples.json.gz'}",
            "--log-output", f"file={out_dir / 'k6.log'}",
            "-e", f"DIAG_BASE_SCRIPT={base_script}",
            "-e", f"DIAG_PREALLOCATED_VUS={preallocated}", str(WRAPPER)]


def vu_workload(read_bench, preallocated):
    """read_bench.run, with its k6 command rewritten for the duration of the call."""
    def run(*args, **kwargs):
        real = read_bench.subprocess
        out_dir = Path(kwargs["output"])
        base = Path(read_bench.ROOT) / "workloads" / "point-read.js"

        def rewritten(argv, **options):
            return real.run(k6_argv(argv, base, preallocated, out_dir), **options)

        read_bench.subprocess = types.SimpleNamespace(
            run=rewritten, DEVNULL=real.DEVNULL, TimeoutExpired=real.TimeoutExpired,
            SubprocessError=real.SubprocessError)
        try:
            return read_bench.run(*args, **kwargs)
        finally:
            read_bench.subprocess = real
    return run


class RoleReversalAdmission(transport.Admission):
    # read_bench then applies the exploratory bound: 100/250/500 RPS, 10 s, once.
    # reversal_admission.check_scope narrows that to 100 RPS point reads.
    exploratory = True

    def validate(self, origin):
        a.need(origin == self.origin, "private origin differs from the explicit peer")
        link.route(self.local, self.peer, False)
        binding = a.bind_session(self.args, "generator")
        return {**binding, "kind": "ROLE_REVERSAL_REMOTE_TRANSPORT_DIAGNOSTIC", "route_checked": True,
                "peer_port": self.args.port, "transport": "operator_trusted_private_http",
                "application_endpoint_identity": "NOT_ATTESTED"}


def check_clock(args):
    a.need(args.confirm_clock_bound is True and type(args.clock_offset_ms) is int
           and type(args.clock_uncertainty_ms) is int and abs(args.clock_offset_ms) <= 1000
           and 1 <= args.clock_uncertainty_ms <= 100, "explicit clock bound required")


def _harness_hashes():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(HERE.iterdir()) if p.suffix in (".py", ".js", ".sh")}


def run(args, out):
    """Admission and pre-evidence, then the workload. Failed runs are kept as recorded."""
    preallocated = a.check_scope(args)
    check_clock(args)
    out = Path(out).resolve()
    a.need(not out.is_relative_to(x.ROOT) and not Path(args.ledger).resolve().is_relative_to(x.ROOT),
           "private output outside the checkout required")
    envelope, envelope_sha = x.load_envelope(args.envelope, args.platform)
    before, before_sha = x.load_resource_before(args.resource_before, args.platform)
    manifest = x.load_fixture(args.dataset)
    _, pre_info = x.load_fixture_verification(
        args.fixture_verification_pre, manifest, args.platform, args.trial_id, phase="pre")
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    receipt = {"kind": KIND, "status": "INCOMPLETE", "classification": a.CLASSIFICATION,
               "ranked_ready": False, "competitive_admission": a.COMPETITIVE,
               "actual_competitive_workloads": 0, "platform": args.platform, "mode": args.mode,
               "rate": args.rate, "seconds": 10, "repeat": 1, "cycle": args.cycle,
               "purpose": args.purpose, "preallocated_vus": preallocated, "max_vus": MAX_VUS,
               "trial_id": args.trial_id, "local": args.local, "peer": args.peer, "port": args.port,
               "fixture": manifest, "resource_envelope": envelope,
               "resource_envelope_sha256": envelope_sha, "resource_before": before,
               "resource_before_sha256": before_sha, "fixture_verification_pre": pre_info,
               "clock": {"offset_ms": args.clock_offset_ms, "uncertainty_ms": args.clock_uncertainty_ms},
               "harness_sha256": _harness_hashes()}

    def save():
        (out / RECEIPT_NAME).write_text(json.dumps(receipt, indent=2, allow_nan=False) + "\n")

    try:
        admission = RoleReversalAdmission(args)
        binding = admission.validate(admission.origin)
        session = a.resource_session(binding, args.trial_id, args.peer, args.local, args.port)
        a.need(before["session"] == session, "resource session does not bind this run")
        # Checked before the claim: a run that cannot send load must not use one up.
        a.need(shutil.which("k6"), "k6 is not installed")
        a.need(os.environ.get("BENCH_USER_TOKEN"), "ordinary-user token missing")
        a.claim_slot(args.ledger, args.cycle, args.purpose)
        receipt.update(binding=binding, status="STARTED")
        save()
        import read_bench
        rc = vu_workload(read_bench, preallocated)(
            args.platform, admission.origin, args.dataset, 0, args.rate, 10, 1, True,
            mode=args.mode, output=str(out / "workload"), remote_admission=admission)
        receipt["workload_exit_code"] = rc
        row, path = None, out / "workload" / "receipt.json"
        if path.is_file() and not path.is_symlink():
            raw = path.read_bytes()
            receipt["workload_sha256"] = hashlib.sha256(raw).hexdigest()
            row = json.loads(raw)
        if rc == 0 and row is not None:
            x.validate_workload_receipt(row, args.platform, args.mode, args.rate, binding)
            a.need(admission.validate(admission.origin) == binding, "admission changed during the run")
            receipt["status"] = OBSERVED
        else:
            receipt.update(status=FAILED, workload_status=None if row is None else row.get("status"))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        receipt.update(status=FAILED, failure_class=type(exc).__name__,
                       failure_reason=str(exc) if isinstance(exc, ValueError) else None)
    save()
    return receipt


def check_workload_row(journal, row):
    if journal["status"] == OBSERVED:
        x.validate_workload_receipt(row, journal["platform"], journal["mode"], journal["rate"],
                                    journal["binding"])
        return
    a.need(isinstance(row, dict) and row.get("remote_transport") == journal["binding"]
           and (row.get("rate"), row.get("seconds"), row.get("repeat")) == (journal["rate"], 10, 1),
           "failed workload receipt belongs to another run")


def check_capture(journal, capture):
    """The SUT capture of this run, bound to its preflight observation and session."""
    capture, capture_sha = x.validate_resource_capture(capture, journal["platform"], journal["trial_id"])
    a.need(capture["before"] == journal["resource_before"],
           "resource capture differs from the preflight observation")
    session = a.resource_session(journal["binding"], journal["trial_id"], journal["peer"],
                                 journal["local"], journal["port"])
    a.need(capture["before"]["session"] == session == capture["after"]["session"],
           "resource observations do not bind this run")
    x.check_runtime_deployment(journal["platform"], capture,
                               journal["fixture_verification_pre"]["deployment_identity"])
    return capture, capture_sha


def window_evidence(journal, capture, window, network_path):
    """SUT samples and interface counters must both cover the measured window."""
    offset, uncertainty = journal["clock"]["offset_ms"], journal["clock"]["uncertainty_ms"]
    return {"resource_alignment": x.validate_resource_alignment(capture, window, offset, uncertainty),
            "network_observation": x.validate_network_observation(
                network_path, journal["trial_id"], window, journal["local"], journal["peer"])}


def reconcile(journal, row, capture, fixture_post, network_path):
    """Check the finished evidence of one run. A failed run stays failed."""
    journal = copy.deepcopy(journal)
    a.need(journal.get("kind") == KIND and journal.get("ranked_ready") is False
           and journal.get("status") in (OBSERVED, FAILED) and journal.get("binding")
           and journal.get("workload_sha256"), "incomplete or changed diagnostic journal")
    check_workload_row(journal, row)
    platform, trial_id = journal["platform"], journal["trial_id"]
    capture, capture_sha = check_capture(journal, capture)
    post = x.validate_fixture_verification_post(fixture_post, journal["fixture"], platform, trial_id)
    pre = journal["fixture_verification_pre"]
    a.need(post["deployment_identity"] == pre["deployment_identity"], "fixture deployment changed")
    journal.update(resource_capture={"sha256": capture_sha}, fixture_verification_post=post,
                   memory_events=capture.get("memory_events"), post_evidence="VALIDATED_WITHOUT_WINDOW")
    window = (row.get("trials") or [{}])[0].get("measurement_window")
    if window:
        x.validate_fixture_temporal(pre, post, window, journal["clock"]["offset_ms"],
                                    journal["clock"]["uncertainty_ms"])
        journal.update(window_evidence(journal, capture, window, network_path),
                       post_evidence="VALIDATED")
    if journal["status"] == OBSERVED:
        journal["status"] = "ROLE_REVERSAL_OBSERVED_REVIEW_REQUIRED"
    return journal


def build_parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="action", required=True)
    runner = sub.add_parser("run", allow_abbrev=False)
    for name in ("local", "peer", "sut", "generator", "target-receipt", "probe-receipt",
                 "historical-sut", "historical-generator", "dataset", "envelope", "resource-before",
                 "fixture-verification-pre", "trial-id", "ledger", "out", "platform", "mode",
                 "cycle", "purpose"):
        runner.add_argument("--" + name, required=True)
    for name in ("port", "rate", "clock-offset-ms", "clock-uncertainty-ms"):
        runner.add_argument("--" + name, type=int, required=True)
    for flag in (*a.CONFIRMATIONS, "confirm_clock_bound"):
        runner.add_argument("--" + flag.replace("_", "-"), action="store_true")
    runner.set_defaults(allow_mutations=False, hosted=False)
    finisher = sub.add_parser("reconcile", allow_abbrev=False)
    for name in ("trial-dir", "resource-capture", "fixture-verification-post",
                 "network-observation", "out"):
        finisher.add_argument("--" + name, required=True)
    return p


def reconcile_files(args):
    folder = Path(args.trial_dir)
    journal = json.loads((folder / RECEIPT_NAME).read_text())
    raw = (folder / "workload" / "receipt.json").read_bytes()
    a.need(hashlib.sha256(raw).hexdigest() == journal.get("workload_sha256"),
           "workload receipt changed after the run")
    result = reconcile(journal, json.loads(raw), json.loads(Path(args.resource_capture).read_text()),
                       json.loads(Path(args.fixture_verification_post).read_text()),
                       args.network_observation)
    with open(args.out, "x") as handle:
        handle.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result


def main(argv=None):
    args = build_parser().parse_args(argv)
    result = run(args, args.out) if args.action == "run" else reconcile_files(args)
    print(json.dumps({key: result.get(key) for key in
                      ("kind", "status", "classification", "ranked_ready", "post_evidence",
                       "failure_reason")}))
    if args.action == "run":
        return 2 if result["status"] == FAILED else 0
    # A failed run stays failed; reconcile answers only whether its evidence holds.
    return 0 if result["post_evidence"] == "VALIDATED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
