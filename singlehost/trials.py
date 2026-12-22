"""One trial: specification, bounded execution and an explicit status for every outcome."""
from __future__ import annotations

from dataclasses import dataclass
import json
import time
from typing import Any

from singlehost import fixtures, profiles, rate
from singlehost.proc import CommandTimeout, StackError
from singlehost.topology import BASE_URL

NOT_MEASURED = "NOT_MEASURED"
# In-flight requests may take their full timeout, then written records are read back, untimed.
GRACE_SECONDS = fixtures.REQUEST_TIMEOUT_MS / 1000 + 60
WARMUP_GRACE_SECONDS = 180  # Signing every fixture user in, with deliberately slow password hashes.
MAX_STEAL_FRACTION = 0.02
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


@dataclass(frozen=True)
class Prepared:
    """What precedes the first resource sample: the warm-up report or the open-loop inputs."""
    warmup: dict[str, Any] | None = None
    open_loop: rate.OpenLoop | None = None


def _options(plan: dict, trial: dict) -> dict[str, int]:
    """One realtime client per unit of concurrency, so the label is the number of subscribers."""
    if not trial["scenario"].startswith("realtime"):
        return {}
    per_second = profiles.REALTIME_EVENTS_PER_SECOND
    return {"clients": trial["concurrency"], "rate": per_second,
            "events": per_second * plan["duration_seconds"]}


def build_spec(plan: dict, trial: dict, fixture_seed: int) -> dict[str, Any]:
    """The `loadgen run` specification; it never carries administrator credentials. The warm-up
    is a separate command that runs before the first resource sample."""
    is_count = plan["model"] == "count"
    return {"schema": 1, "trial_id": trial["trial_id"], "scenario": trial["scenario"],
            "model": plan["model"], "concurrency": trial["concurrency"],
            "duration_ms": 0 if is_count else plan["duration_seconds"] * 1000,
            "requests": plan["requests"] if is_count else 0,
            "warmup_ms": 0, "seed": plan["seed"],
            "timeout_ms": fixtures.REQUEST_TIMEOUT_MS, "base_url": BASE_URL,
            "post_count": plan["dataset"], "fixture_seed": fixture_seed,
            "users_file": fixtures.USERS_PATH, "options": _options(plan, trial)}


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
    if result["scenario"] == "realtime_reconnect" and not realtime.get("reconnects"):
        reasons.append("realtime_no_reconnects")
    if result.get("capacity_exhausted"):
        reasons.append("capacity_exhausted")
    if result["valid_ops"] == 0:
        reasons.append("no_valid_operations")
    return ("INVALID" if reasons else "VALID"), reasons


def limiting_reasons(resources: dict) -> list[str]:
    """Why the generator or the hypervisor, not the system under test, limited a trial."""
    reasons = []
    if resources.get("generator_saturated") is True:
        reasons.append("generator_saturated")
    # Steal is counted over the sampled interval, which is slightly longer than the timed window.
    steal = resources.get("host", {}).get("steal_us")
    if type(steal) not in (int, float):
        return reasons
    window = resources.get("interval") or resources["window"]
    length = (window["end_unix_ms"] - window["start_unix_ms"]) * 1000
    if length <= 0:
        return [*reasons, "invalid_resource_interval"]
    if steal > MAX_STEAL_FRACTION * length:
        reasons.append(f"host_steal={steal / length:.1%} of the window (limit "
                       f"{MAX_STEAL_FRACTION:.0%})")
    return reasons


def apply_resources(row: dict, resources: dict) -> dict[str, Any]:
    """Invalidate a measured trial that the generator or the hypervisor limited. NOT_MEASURED
    proves neither, so it stays visible in the resource row and is not a reason."""
    if row["status"] not in ("VALID", "INVALID"):
        return row
    reasons = limiting_reasons(resources)
    if not reasons:
        return row
    return {**row, "status": "INVALID", "reasons": [*row["reasons"], *reasons]}


def unmeasured(plan: dict, trial: dict, status: str, reasons: list[str]) -> dict[str, Any]:
    """An explicit record for a trial without a usable measurement."""
    return {"schema": 1, "trial_id": trial["trial_id"], "scenario": trial["scenario"],
            "model": plan["model"], "concurrency": trial["concurrency"],
            "elapsed_ns": NOT_MEASURED, "valid_ops": NOT_MEASURED, "latency": None,
            "histogram": None, "status": status, "reasons": reasons}


def _warm_up(stack: Any, plan: dict, trial: dict, manifest: dict) -> dict[str, Any]:
    spec = {**build_spec(plan, trial, manifest["seed"]),
            "warmup_ms": plan["warmup_seconds"] * 1000}
    output = stack.exec("loadgen", "/loadgen", "warmup", label="warm-up", stdin=json.dumps(spec),
                        timeout=plan["warmup_seconds"] + WARMUP_GRACE_SECONDS)
    report = json.loads(output)
    if report["trial_id"] != trial["trial_id"] or type(report["valid_ops"]) is not int:
        raise ValueError("unusable warm-up report")
    return report


def prepare_trial(stack: Any, plan: dict, trial: dict, manifest: dict, users: dict) -> Prepared:
    """Sign in and warm up. Must finish before the first resource sample."""
    try:
        if plan["model"] == "rate":
            return Prepared(open_loop=rate.prepare_trial(
                stack, trial, manifest, users, rate=plan["rate"], seconds=plan["duration_seconds"]))
        return Prepared(warmup=_warm_up(stack, plan, trial, manifest))
    except CommandTimeout:
        stack.restart("loadgen")
        raise
    except (ValueError, KeyError, TypeError) as exc:
        raise StackError("the warm-up returned no usable report") from exc


def _generate(stack: Any, plan: dict, trial: dict, manifest: dict, prepared: Prepared,
              remaining: float) -> dict[str, Any]:
    if plan["model"] == "rate":
        return rate.run_trial(stack, trial, prepared.open_loop)
    allowed = (remaining + COUNT_GRACE_SECONDS if plan["model"] == "count"
               else plan["duration_seconds"] + GRACE_SECONDS)
    output = stack.exec("loadgen", "/loadgen", "run", label="load generator",
                        stdin=json.dumps(build_spec(plan, trial, manifest["seed"])),
                        timeout=allowed)
    return json.loads(output)


def execute_trial(stack: Any, plan: dict, trial: dict, manifest: dict, prepared: Prepared,
                  remaining: float, clock: Any = time) -> tuple[dict[str, Any], float]:
    """Return the measurement row (window always present) and the seconds charged to the budget.

    A duration or rate trial that returns a result is charged its planned seconds: operations in
    flight at the end make it slightly longer, and that must not make an accepted plan unfinishable.
    A trial that times out or fails is charged what it used, so a hanging stack cannot run past the
    cap. A count trial has no planned time and is always charged what it used.
    """
    started, wall = clock.monotonic(), round(clock.time() * 1000)
    is_count = plan["model"] == "count"

    def failed(status: str, reason: str) -> tuple[dict[str, Any], float]:
        spent = clock.monotonic() - started
        window = {"started_unix_ms": wall, "ended_unix_ms": wall + max(1, round(spent * 1000))}
        return {**unmeasured(plan, trial, status, [reason]), **window}, spent

    try:
        result = _generate(stack, plan, trial, manifest, prepared, remaining)
        check_result(result, trial, plan["model"])
    except CommandTimeout:
        stack.restart("k6" if plan["model"] == "rate" else "loadgen")
        return failed("TIMEOUT", "hard_timeout")
    except StackError as exc:
        return failed("FAILED", str(exc))
    except (ValueError, KeyError, TypeError):
        return failed("FAILED", "unusable_generator_result")
    status, reasons = classify(result)
    seconds = result["elapsed_ns"] / NANO if is_count else plan["duration_seconds"]
    if seconds > remaining:
        status, reasons = "INVALID", [*reasons, "measured_budget_exceeded"]
    return {**result, "status": status, "reasons": reasons}, seconds
