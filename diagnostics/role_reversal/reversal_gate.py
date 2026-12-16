#!/usr/bin/env python3
"""Fail-closed gates of the role-reversal diagnostic, run on the Generator.

A gate passes only on positive proof: a missing, empty, malformed or unsuccessful
input stops the campaign. Dropped or slow requests are a result and pass; invalid
responses or incomplete evidence do not. Run from the checkout root with
PYTHONPATH set to the checkout.
"""
import argparse
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path

import exploratory_trial as x
import link_admission as link
import reversal_admission as a
import reversal_trial as tr

MAX_CLOCK_BOUND_MS = 20
TRACKING_FIELDS = 14
# chrony reference IDs of an unsynchronised or free-running local clock.
UNSYNCHRONISED_REFERENCES = ("00000000", "7F7F0101")
MAX_SAMPLE_GAP_MS = 3000
# Exit statuses on the Generator; the sut-* files are copied from the SUT.
EXIT_FILES = ("capture.exit", "sut-net.exit", "sut-sample.exit", "net.exit", "sample.exit", "ping.exit")
ARTIFACTS = ("before-observation.json", "sut-capture.json", "net-sut.jsonl", "net-generator.jsonl",
             "sample-sut.jsonl", "sample-sut.jsonl.pg", "sample-generator.jsonl", "ping.txt",
             "run/diagnostic-receipt.json", "run/workload/receipt.json", "run/workload/trial-1.json",
             "run/workload/plan.json", "run/workload/k6-samples.json.gz")


def clock_bound_ms(text):
    """Error bound of one host, from `chronyc -c tracking; echo exit=$?`."""
    lines = text.strip().splitlines()
    a.need(len(lines) == 2 and lines[1] == "exit=0", "clock command failed or returned no observation")
    fields = lines[0].split(",")
    a.need(len(fields) == TRACKING_FIELDS, "unexpected chrony tracking output")
    reference, stratum, leap = fields[0], fields[2], fields[13]
    a.need(stratum.isdigit() and 1 <= int(stratum) <= 15 and leap == "Normal"
           and reference not in UNSYNCHRONISED_REFERENCES, "clock is not synchronised")
    offset, delay, dispersion = (float(fields[index]) for index in (4, 10, 11))
    a.need(all(math.isfinite(value) for value in (offset, delay, dispersion))
           and delay >= 0 and dispersion >= 0, "non-finite or negative clock value")
    return (abs(offset) + dispersion + delay / 2) * 1000


def check_clocks(sut_text, generator_text):
    bounds = {"sut_ms": clock_bound_ms(sut_text), "generator_ms": clock_bound_ms(generator_text)}
    total = sum(bounds.values())
    a.need(total <= MAX_CLOCK_BOUND_MS, f"clock bound {total:.3f} ms exceeds {MAX_CLOCK_BOUND_MS} ms")
    return {**bounds, "total_ms": total}


def check_files(folder):
    for name in EXIT_FILES:
        path = folder / name
        a.need(path.is_file() and path.read_text().strip() == "0", f"{name} is missing or not zero")
    for name in ARTIFACTS:
        path = folder / name
        a.need(path.is_file() and not path.is_symlink() and path.stat().st_size > 0,
               f"mandatory artifact missing or empty: {name}")


def check_workload(folder, cycle, purpose):
    """A clean pass, or a recorded performance failure with complete evidence."""
    journal = json.loads((folder / "run" / tr.RECEIPT_NAME).read_text())
    raw = (folder / "run" / "workload" / "receipt.json").read_bytes()
    row = json.loads(raw)
    a.need(journal.get("kind") == tr.KIND and journal.get("ranked_ready") is False
           and journal.get("binding") and (journal.get("cycle"), journal.get("purpose")) == (cycle, purpose)
           and journal.get("workload_sha256") == hashlib.sha256(raw).hexdigest(),
           "diagnostic receipt does not describe this run")
    a.need(journal["status"] in (tr.OBSERVED, tr.FAILED) and "failure_class" not in journal,
           f"run was not completed: {journal.get('failure_class')} {journal.get('failure_reason')}")
    tr.check_workload_row(journal, row)
    a.need(len(row["trials"]) == 1, "exactly one trial expected")
    trial = row["trials"][0]
    a.need(trial["status"] in ("DIAGNOSTIC_PASS", "FAIL") and not trial.get("failure_stage")
           and not trial.get("failure_class"),
           f"invalid evidence: {trial['status']} {trial.get('failure_stage')}")
    a.need(trial.get("private_route_rechecked") is True and trial.get("private_post_checks") == 3,
           "final admission or post-run authorisation is not proven")
    counts = trial["counts"]
    a.need(type(counts["invalid"]) is int and counts["invalid"] == 0, "invalid responses")
    a.need(counts["valid"] > 0, "no request completed")
    # k6 fails a run only on invalid or dropped requests; anything else is a fault.
    a.need(trial["status"] == "DIAGNOSTIC_PASS" or counts["dropped"] > 0,
           "the failed run is not explained by dropped offers")
    return journal, row, trial


def _covers(times, window, what):
    a.need(times and times[0] <= window["start_unix_ms"] and times[-1] >= window["end_unix_ms"]
           and all(0 <= later - earlier <= MAX_SAMPLE_GAP_MS for earlier, later in zip(times, times[1:])),
           f"{what} does not cover the measured window")


def check_sampler(path, window):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    a.need(rows and "sampler_cpu_seconds" in rows[-1], f"{path.name} did not finish")
    _covers([row["wall_ms"] for row in rows[:-1]], window, path.name)


def check_database(path, window):
    lines = [line for line in path.read_text().splitlines() if line]
    a.need(all(line.startswith(("act|", "db|")) for line in lines), "PostgreSQL sampling reported an error")
    _covers([int(line.split("|")[1]) for line in lines if line.startswith("db|")], window,
            "PostgreSQL sampling")


def check_ping(path, window):
    text = path.read_text()
    a.need(re.search(r"^\d+ packets transmitted, [1-9]\d* received", text, re.M), "ping did not complete")
    replies = [float(stamp) * 1000 for stamp in re.findall(r"^\[(\d+\.\d+)\] \d+ bytes from", text, re.M)]
    a.need(any(window["start_unix_ms"] <= at <= window["end_unix_ms"] for at in replies),
           "no ping reply inside the measured window")


def check_run(folder, cycle, purpose):
    """Everything one run must have produced before another may start."""
    check_files(folder)
    journal, row, trial = check_workload(folder, cycle, purpose)
    window = trial["measurement_window"]
    capture = json.loads((folder / "sut-capture.json").read_text())
    a.need(capture.get("failure_class") is None, "SUT capture recorded a failure")
    capture, _ = tr.check_capture(journal, capture)
    network = folder / "network.jsonl"
    with open(network, "x") as handle:
        handle.write((folder / "net-generator.jsonl").read_text() + (folder / "net-sut.jsonl").read_text())
    tr.window_evidence(journal, capture, window, network)
    check_sampler(folder / "sample-sut.jsonl", window)
    check_sampler(folder / "sample-generator.jsonl", window)
    check_database(folder / "sample-sut.jsonl.pg", window)
    check_ping(folder / "ping.txt", window)
    return {"cycle": cycle, "purpose": purpose, "trial_status": trial["status"],
            "counts": trial["counts"], "latency_ms": trial.get("latency_ms"),
            "workload_sha256": journal["workload_sha256"]}


def pass_run(args):
    summary = check_run(Path(args.run_dir), args.cycle, args.purpose)
    a.clear_slot(args.ledger, args.cycle, args.purpose, summary["workload_sha256"])
    return summary


def pass_cycle(args):
    for purpose in ("warmup", "trial"):
        folder = Path(args.run_root) / purpose
        reconciled = json.loads((folder / "reconciled.json").read_text())
        a.need(reconciled.get("post_evidence") == "VALIDATED", f"{purpose} evidence did not reconcile")
        a.need((folder / "analysis.json").stat().st_size > 0, f"{purpose} analysis is empty")
    a.complete_cycle(args.ledger, args.cycle)
    return {"cycle": args.cycle, "complete": True}


def pass_clocks(args):
    return check_clocks(Path(args.sut).read_text(), Path(args.generator).read_text())


def pass_start(args):
    a.check_campaign(args.ledger, args.cycle)
    identity = a.current_identity()
    a.need(identity["commit"] == args.commit and identity["clean"] is True,
           "this checkout is not the clean authorized revision")
    a.bind_revision(args.ledger, args.cycle, args.commit)
    return {"cycle": args.cycle, "commit": args.commit}


def pass_receipts(args):
    (sut, sut_sha), (generator, generator_sha) = link.receipt(args.sut), link.receipt(args.generator)
    record = a.check_captures(sut, generator, args.sut_exit, args.generator_exit, args.nonce, args.commit)
    return {"official_admission": record["official_admission"],
            "receipt_sha256": {"sut": sut_sha, "generator": generator_sha}}


def pass_host(args):
    """The receipt was taken on this host, and this host is the expected reversed one."""
    row, _ = link.receipt(args.receipt)
    identity = a.current_identity()
    a.need(row.get("role") == args.role, "host receipt names another role")
    a.check_host(row, identity)
    hist_sut, _ = link.receipt(args.historical_sut)
    hist_gen, _ = link.receipt(args.historical_generator)
    a.check_reversed_identity(args.role, identity["machine_id"], hist_sut, hist_gen)
    return {"role": args.role}


def record_stop(args):
    a.stop_campaign(args.ledger, args.reason)
    return {"reason": args.reason}


def record(log, gate, passed, detail):
    line = {"kind": "ROLE_REVERSAL_GATE", "classification": a.CLASSIFICATION, "ranked_ready": False,
            "gate": gate, "passed": passed, "detail": detail, "unix": int(time.time())}
    with os.fdopen(os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as handle:
        handle.write(json.dumps(line) + "\n")


def build_parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="gate", required=True)
    for gate, handler, names in (("clock", pass_clocks, ("sut", "generator")),
                                 ("run", pass_run, ("run-dir", "ledger", "cycle", "purpose")),
                                 ("cycle", pass_cycle, ("run-root", "ledger", "cycle")),
                                 ("start", pass_start, ("ledger", "cycle", "commit")),
                                 ("receipts", pass_receipts, ("sut", "generator", "nonce", "commit")),
                                 ("host", pass_host, ("role", "receipt", "historical-sut",
                                                      "historical-generator")),
                                 ("stop", record_stop, ("ledger", "reason"))):
        command = sub.add_parser(gate, allow_abbrev=False)
        for name in names:
            command.add_argument("--" + name, required=True)
        for name in ("sut-exit", "generator-exit") if gate == "receipts" else ():
            command.add_argument("--" + name, type=int, required=True)
        command.add_argument("--log")
        command.set_defaults(handler=handler)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        passed, detail = True, args.handler(args)
    except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError) as exc:
        passed, detail = False, f"{type(exc).__name__}: {exc}"
    if args.log:
        record(args.log, args.gate, passed, detail)
    print(f"      gate {args.gate} {'passed' if passed else 'FAILED'}: {json.dumps(detail)}")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
