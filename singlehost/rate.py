"""Fixed arrival rate (open loop) through the unchanged research path.

The workload plan and accounting come from read_bench.py and the script is workloads/point-read.js
with its finite_flat_v1 scheduler, run by a pinned k6 container on the private Compose network.
The limits of that path therefore apply here too and are refused, not adapted. Its records carry
model "rate" and are never merged with the closed-loop models.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any

import read_bench
import seed_ruxbase
from singlehost.proc import CommandError, StackError, write_private_json
from singlehost.topology import BASE_URL

K6_IMAGE = ("grafana/k6:2.4.0@sha256:"
            "d41bb79cd8de5a7ad619b53570e3712633e8bff0937010a5c6c57a4747e7a276")
SCENARIO_MODES = {"read_one": "read", "mixed_80_20": "mixed"}
PLANNING_ORIGIN = "http://127.0.0.1:18090"  # read_bench only plans for loopback; replaced below.
TENANT, OWNER, WRITE_PERCENT = 0, 0, 20
PLAN_FILE = "k6-plan.json"
SETUP_AND_TEARDOWN_SECONDS = 90
LOGIN_SECONDS = 30
WORKLOAD_NOTE = ("single-user, single-tenant workload: every request is signed in as one user of one "
                 "tenant; concurrency is the number of preallocated virtual users, not a controlled "
                 "level")
K6_THRESHOLD_EXIT = 99  # Dropped or invalid iterations; the summary is still complete.


class RateError(StackError):
    pass


def build_plan(scenario: str, manifest: dict, rate: int, seconds: int) -> dict[str, Any]:
    if scenario not in SCENARIO_MODES:
        raise RateError(f"the rate model does not support {scenario}")
    try:
        planned = read_bench.plan("ruxbase", PLANNING_ORIGIN, manifest, TENANT, rate, seconds)
        workload = read_bench.extend_plan(planned, SCENARIO_MODES[scenario], WRITE_PERCENT, OWNER)
    except ValueError as exc:
        raise RateError(f"the open-loop path refuses this rate workload: {exc} "
                        f"(rates {', '.join(map(str, read_bench.RATES))}; 10 to 45 seconds; "
                        "mixed_80_20 only 10/s for 10 to 15 seconds)") from exc
    return {**workload, "origin": BASE_URL}


def user_token(stack: Any, users: dict) -> str:
    user_id = seed_ruxbase.dataset.record_id("u", TENANT * 2 + OWNER)
    client = seed_ruxbase.Client(stack.app_port(), LOGIN_SECONDS)
    try:
        return seed_ruxbase.auth(client, seed_ruxbase.NAMES["users"], users[user_id]["email"],
                                 users[user_id]["password"], user_id)
    except (seed_ruxbase.SeedError, OSError, KeyError) as exc:
        raise RateError("the ordinary user could not sign in") from exc


def _milliseconds(latency: dict | None, name: str) -> int | None:
    return round(latency[name] * 1000) if latency else None


def to_result(summary: dict, workload: dict, trial: dict) -> dict[str, Any]:
    """Convert the validated k6 summary to the trial-result contract. What k6 does not report
    stays NOT_MEASURED; it has no mergeable histogram."""
    accounted = read_bench.validate_summary(summary, workload["rate"], workload["seconds"])
    accounted = read_bench.validate_mode(summary, accounted, workload["mode"], workload)
    failures = read_bench.validate_failures(summary, required=True)
    started = summary.get("scenario_start_ms")
    if type(started) not in (int, float) or started <= 0:
        raise ValueError("missing scenario start")
    mutations = accounted.get("mutation_counts", {})
    latency, valid = summary["latency_ms"], summary["valid"]
    timeouts, transport = failures["transport_timeout"], failures["transport_other"]
    return {
        "schema": 1, "trial_id": trial["trial_id"], "scenario": trial["scenario"],
        "model": "rate", "concurrency": trial["concurrency"], "offered_rate": workload["rate"],
        "workload_note": WORKLOAD_NOTE,
        "arrival_scheduler": summary["arrival_scheduler"],
        "started_unix_ms": round(started),
        "ended_unix_ms": round(started) + workload["seconds"] * 1000,
        "elapsed_ns": workload["seconds"] * 10 ** 9,
        "attempted": summary["iterations"], "completed": summary["iterations"] - timeouts - transport,
        "successful": valid, "valid_ops": valid,
        "http_errors": failures["http_429"] + failures["http_5xx"] + failures["http_other"],
        "timeouts": timeouts, "transport_errors": transport,
        "semantic_failures": (mutations["write_attempts"] - mutations["restored_writes"]
                              if mutations else 0),
        "incorrect_bodies": failures["semantic_mismatch"], "unexpected_authz": 0,
        "dropped": summary["dropped"], "status_counts": "NOT_MEASURED",
        "latency": {"count": valid, "min_us": None, "max_us": None, "mean_us": None,
                    "p50_us": _milliseconds(latency, "p(50)"), "p90_us": None,
                    "p95_us": _milliseconds(latency, "p(95)"),
                    "p99_us": _milliseconds(latency, "p(99)"), "p999_us": None},
        "histogram": None, "generator": {"cpu_us": "NOT_MEASURED", "workers": "NOT_MEASURED"},
        "capacity_exhausted": False, "error_samples": [],
    }


@dataclass(frozen=True)
class OpenLoop:
    """A prepared open-loop trial: its plan is in place and its user is signed in."""
    workload: dict[str, Any]
    token: str = field(repr=False)


def prepare_trial(stack: Any, trial: dict, manifest: dict, users: dict, *, rate: int,
                  seconds: int) -> OpenLoop:
    """Everything that would otherwise reach the server between the first resource sample and
    the measured window."""
    workload = build_plan(trial["scenario"], manifest, rate, seconds)
    write_private_json(stack.secrets_dir / PLAN_FILE, workload)
    return OpenLoop(workload, user_token(stack, users))


def run_trial(stack: Any, trial: dict, prepared: OpenLoop) -> dict[str, Any]:
    env = {"BENCH_READ_PLAN": f"/secrets/{PLAN_FILE}", "BENCH_SUMMARY_PATH": "stdout",
           "BENCH_USER_TOKEN": prepared.token}
    try:
        output = stack.exec("k6", "k6", "run", "--quiet", "--no-usage-report",
                            "/workloads/point-read.js", label="open-loop trial", env=env,
                            timeout=prepared.workload["seconds"] + SETUP_AND_TEARDOWN_SECONDS)
    except CommandError as exc:
        if exc.returncode != K6_THRESHOLD_EXIT:
            raise
        output = exc.stdout
    try:
        return to_result(json.loads(output), prepared.workload, trial)
    except (ValueError, KeyError, TypeError) as exc:
        raise RateError("the open-loop generator returned no usable summary") from exc
