"""One trial: specification, bounded execution and an explicit status for every outcome."""
from __future__ import annotations

import json
import time
from typing import Any

from singlehost import fixtures, rate
from singlehost.proc import CommandTimeout, StackError
from singlehost.topology import BASE_URL

NOT_MEASURED = "NOT_MEASURED"
# In-flight requests may take their full timeout, then written records are read back, untimed.
GRACE_SECONDS = fixtures.REQUEST_TIMEOUT_MS / 1000 + 60
# The generator cannot stop a fixed request count by time, so this is how far such a trial may
# overrun the budget before it is killed and recorded as TIMEOUT.
COUNT_GRACE_SECONDS = 30
COUNTERS = ("attempted", "completed", "successful", "valid_ops", "http_errors", "timeouts",
            "transport_errors", "semantic_failures", "incorrect_bodies", "unexpected_authz",
            "dropped", "started_unix_ms", "ended_unix_ms", "elapsed_ns")
MUST_BE_ZERO = ("http_errors", "timeouts", "transport_errors", "semantic_failures",
                "incorrect_bodies", "unexpected_authz", "dropped")
REALTIME_MUST_BE_ZERO = ("missing", "duplicates", "unexpected")
NANO = 1_000_000_000


def build_spec(plan: dict, trial: dict, fixture_seed: int) -> dict[str, Any]:
    """The `loadgen run` specification; it never carries administrator credentials."""
    is_count = plan["model"] == "count"
    return {"schema": 1, "trial_id": trial["trial_id"], "scenario": trial["scenario"],
            "model": plan["model"], "concurrency": trial["concurrency"],
            "duration_ms": 0 if is_count else plan["duration_seconds"] * 1000,
            "requests": plan["requests"] if is_count else 0,
            "warmup_ms": plan["warmup_seconds"] * 1000, "seed": plan["seed"],
            "timeout_ms": fixtures.REQUEST_TIMEOUT_MS, "base_url": BASE_URL,
            "post_count": plan["dataset"], "fixture_seed": fixture_seed,
            "users_file": fixtures.USERS_PATH, "options": {}}


def check_result(result: Any, trial: dict, model: str) -> None:
    """Reject answers for another trial and counters that do not add up."""
    if not isinstance(result, dict):
        raise ValueError("result is not an object")
    wanted = {"schema": 1, "trial_id": trial["trial_id"], "scenario": trial["scenario"],
              "model": model, "concurrency": trial["concurrency"]}
    if any(result.get(key) != value for key, value in wanted.items()):
        raise ValueError("result belongs to another trial")
    if any(type(result.get(name)) is not int or result[name] < 0 for name in COUNTERS):
        raise ValueError("missing or invalid counter")
    if not result["valid_ops"] == result["successful"] <= result["completed"] <= result["attempted"]:
        raise ValueError("counters do not add up")
    if result["elapsed_ns"] == 0 or result["ended_unix_ms"] < result["started_unix_ms"]:
        raise ValueError("invalid measured window")
    if result["latency"]["count"] != result["valid_ops"] and "realtime" not in result:
        raise ValueError("latency samples do not match the valid operations")


def classify(result: dict) -> tuple[str, list[str]]:
    reasons = [f"{name}={result[name]}" for name in MUST_BE_ZERO if result[name]]
    realtime = result.get("realtime") or {}
    reasons += [f"realtime_{name}={realtime[name]}" for name in REALTIME_MUST_BE_ZERO
                if realtime.get(name)]
    if result.get("capacity_exhausted"):
        reasons.append("capacity_exhausted")
    if result["valid_ops"] == 0:
        reasons.append("no_valid_operations")
    return ("INVALID" if reasons else "VALID"), reasons


def unmeasured(plan: dict, trial: dict, status: str, reasons: list[str]) -> dict[str, Any]:
    """An explicit record for a trial without a usable measurement."""
    return {"schema": 1, "trial_id": trial["trial_id"], "scenario": trial["scenario"],
            "model": plan["model"], "concurrency": trial["concurrency"],
            "elapsed_ns": NOT_MEASURED, "valid_ops": NOT_MEASURED, "latency": None,
            "histogram": None, "status": status, "reasons": reasons}


def _generate(stack: Any, plan: dict, trial: dict, manifest: dict, users: dict,
              remaining: float) -> dict[str, Any]:
    if plan["model"] == "rate":
        return rate.run_trial(stack, trial, manifest, users, rate=plan["rate"],
                              seconds=plan["duration_seconds"])
    is_count = plan["model"] == "count"
    allowed = (remaining + COUNT_GRACE_SECONDS if is_count
               else plan["duration_seconds"] + GRACE_SECONDS)
    output = stack.exec("loadgen", "/loadgen", "run", label="load generator",
                        stdin=json.dumps(build_spec(plan, trial, manifest["seed"])),
                        timeout=plan["warmup_seconds"] + allowed)
    return json.loads(output)


def execute_trial(stack: Any, plan: dict, trial: dict, manifest: dict, users: dict,
                  remaining: float, clock: Any = time) -> tuple[dict[str, Any], float]:
    """Return the measurement row (window always present) and the seconds charged to the budget."""
    started, wall = clock.monotonic(), round(clock.time() * 1000)

    def failed(status: str, reason: str) -> tuple[dict[str, Any], float]:
        spent = clock.monotonic() - started
        window = {"started_unix_ms": wall, "ended_unix_ms": wall + max(1, round(spent * 1000))}
        return {**unmeasured(plan, trial, status, [reason]), **window}, spent

    try:
        result = _generate(stack, plan, trial, manifest, users, remaining)
        check_result(result, trial, plan["model"])
    except CommandTimeout:
        stack.restart("k6" if plan["model"] == "rate" else "loadgen")
        return failed("TIMEOUT", "hard_timeout")
    except StackError as exc:
        return failed("FAILED", str(exc))
    except (ValueError, KeyError, TypeError):
        return failed("FAILED", "unusable_generator_result")
    status, reasons = classify(result)
    seconds = result["elapsed_ns"] / NANO
    if seconds > remaining:
        status, reasons = "INVALID", [*reasons, "measured_budget_exceeded"]
    return {**result, "status": status, "reasons": reasons}, seconds
