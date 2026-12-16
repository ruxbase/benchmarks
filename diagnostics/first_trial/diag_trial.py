#!/usr/bin/env python3
"""Diagnostic only: the merged exploratory trial with a different preallocated VU count.

Admission, containment and recording are the merged code, called unchanged
through exploratory_trial.run's workload_fn parameter. Only the k6 command
differs: it runs diagnostic-read.js (the merged point-read.js with preallocated
VUs overridden) and keeps raw samples. The receipt is then relabelled so it can
never be reconciled as an exploratory result.
"""
import argparse
import hashlib
import json
import sys
import types
from pathlib import Path

VARIANTS = (10, 100)
MAX_VUS = 1000
KIND = "DIAGNOSTIC_VU_VARIANT_TRIAL"
HERE = Path(__file__).resolve().parent
WRAPPER = HERE / "diagnostic-read.js"
SCOPE = {"platform": "ruxbase", "mode": "read", "rate": 100}


def k6_argv(argv, base_script, preallocated, out_dir):
    """Rewrite exactly the merged point-read invocation; refuse anything else."""
    if preallocated not in VARIANTS:
        raise ValueError("preallocated VUs must be 10 or 100")
    if list(argv[1:]) != ["run", "--new-machine-readable-summary=false", "--quiet", str(base_script)]:
        raise ValueError("unexpected k6 invocation; refusing to rewrite")
    return [*argv[:-1], "--out", f"json={out_dir / 'k6-samples.json.gz'}",
            "--log-output", f"file={out_dir / 'k6.log'}",
            "-e", f"DIAG_BASE_SCRIPT={base_script}",
            "-e", f"DIAG_PREALLOCATED_VUS={preallocated}", str(WRAPPER)]


def check_scope(args):
    """The owner authorised Ruxbase read at 100 RPS and nothing else."""
    for name, value in SCOPE.items():
        if getattr(args, name, None) != value:
            raise ValueError(f"diagnostic scope requires {name}={value}")


def workload_fn(read_bench, preallocated):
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


def relabel(trial_dir, preallocated, purpose):
    """Keep the receipt exactly as written, then mark the live copy diagnostic."""
    path = trial_dir / "exploratory-receipt.json"
    raw = path.read_bytes()
    with open(trial_dir / "exploratory-receipt.as-run.json", "xb") as handle:
        handle.write(raw)
    harness = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
               for p in sorted(HERE.iterdir()) if p.suffix in (".py", ".js")}
    marked = {**json.loads(raw), "kind": KIND, "diagnostic": {
        "purpose": purpose, "preallocated_vus": preallocated, "max_vus": MAX_VUS,
        "replaces_first_exploratory_trial": False,
        "as_run_receipt_sha256": hashlib.sha256(raw).hexdigest(), "harness_sha256": harness}}
    path.write_text(json.dumps(marked, indent=2, allow_nan=False) + "\n")
    return marked


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--preallocated-vus", type=int, choices=VARIANTS, required=True)
    parser.add_argument("--purpose", choices=("warmup", "trial"), required=True)
    own, trial_args = parser.parse_known_args(argv)
    sys.path.insert(0, str(Path(own.checkout).resolve()))
    import exploratory_trial
    import read_bench
    merged_run = exploratory_trial.run

    def scoped_run(args, out):
        check_scope(args)
        live = Path(out).resolve()
        merged_run(args, out, workload_fn=workload_fn(read_bench, own.preallocated_vus))
        return relabel(live, own.preallocated_vus, own.purpose)

    exploratory_trial.run = scoped_run
    sys.argv = ["exploratory_trial.py", "run", *trial_args]
    try:
        return exploratory_trial.main()
    finally:
        exploratory_trial.run = merged_run


if __name__ == "__main__":
    raise SystemExit(main())
