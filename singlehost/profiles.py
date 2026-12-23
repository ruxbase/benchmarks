"""Profile configuration, strict validation and plan compilation (no I/O beyond the config)."""
from __future__ import annotations

import json
import math
import re
from typing import Any

from bench import ROOT
import read_bench
from sources import load_lock

CONFIG_PATH = ROOT / "configs/single-host.json"
REVISION = re.compile(r"[0-9a-f]{40}")
SEED = 42
FIXED_PROFILES = ("quick", "standard")
ARMS = ("baseline", "candidate")
MINIMUM_PAIRS = 3  # compare.py gives no verdict below this many repetitions.
REALTIME_EVENTS_PER_SECOND = 20
MAX_REALTIME_DELIVERIES = 5_000_000  # The load generator refuses more.
# Rough, unmeasured setup guidance shown by `plan`; never used as a result.
SETUP_ESTIMATE = {
    "status": "ESTIMATE_UNVERIFIED",
    "cold_build": "several minutes",
    "cold_provisioning": "grows with the dataset; API seeding of 100000 posts can take tens of minutes",
    "warm_snapshot_restore": "seconds to a few minutes",
}
OUTPUT_FILES = ("manifest.json", "environment.json", "measurements.jsonl", "resources.jsonl",
                "validation.json", "summary.json", "results.csv", "report.md", "report.html",
                "charts/", "SHA256SUMS")


class ConfigError(ValueError):
    pass


def require(condition: object, message: str) -> None:
    if not condition:
        raise ConfigError(message)


def load_config() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text())


def positive_int(value: object, name: str) -> int:
    require(type(value) is int and value > 0, f"{name} must be a positive integer")
    return value


def check_revision(value: str, name: str = "revision") -> str:
    require(isinstance(value, str) and REVISION.fullmatch(value),
            f"{name} must be a full 40-character commit id")
    return value


def _selection(cfg: dict, profile: str, overrides: dict) -> dict:
    base = cfg["profiles"][profile]
    if profile in FIXED_PROFILES:
        fixed = [k for k in ("dataset", "concurrency", "duration", "repetitions", "scenarios",
                             "requests", "rate") if overrides.get(k) is not None
                 and not (k == "repetitions" and overrides.get("arms"))]
        require(not fixed, f"the {profile} profile is fixed; use `run` to override: {', '.join(fixed)}")
    limits = cfg["extended_limits"]

    def chosen(name: str) -> Any:
        """An explicit 0 or empty list is an error to report, never a request for the default."""
        value = overrides.get(name)
        return base[name] if value is None else value

    scenarios = chosen("scenarios")
    require(scenarios, "select at least one scenario")
    unknown = [s for s in scenarios if s not in cfg["scenarios"]]
    require(not unknown, f"unknown scenario: {', '.join(unknown)}")
    require(len(set(scenarios)) == len(scenarios), "duplicate scenario")
    dataset = chosen("dataset")
    require(dataset in limits["datasets"], f"dataset must be one of {limits['datasets']}")
    concurrency = chosen("concurrency")
    require(concurrency, "select at least one concurrency")
    require(all(c in limits["concurrency"] for c in concurrency),
            f"concurrency must be chosen from {limits['concurrency']}")
    require(len(set(concurrency)) == len(concurrency), "duplicate concurrency")
    repetitions = positive_int(chosen("repetitions"), "runs")
    require(repetitions <= limits["max_repetitions"], "too many runs")
    return {"scenarios": list(scenarios), "dataset": dataset,
            "concurrency": list(concurrency), "repetitions": repetitions}


def _open_loop_concurrency(rate: int, explicit: list | None) -> list[int]:
    """Arrivals decide the concurrency of an open loop, so the only honest label is the number
    of virtual users that k6 preallocates (more join, up to its maximum, when requests are slow)."""
    users = preallocated_users(rate)
    require(explicit is None or len(explicit) == 1,
            "the rate model ignores concurrency; give at most one value with --rate")
    require(explicit in (None, [users]),
            f"the rate model does not control concurrency: rate {rate} preallocates {users} "
            "virtual users; leave --concurrency out")
    return [users]


def preallocated_users(rate: int) -> int:
    """The same expression as `options` in workloads/point-read.js."""
    return min(1000, max(10, math.ceil(rate / 10)))


def _check_realtime(scenarios: list, concurrency: list, seconds: int) -> None:
    if any(name.startswith("realtime") for name in scenarios):
        deliveries = max(concurrency) * seconds * REALTIME_EVENTS_PER_SECOND
        require(deliveries <= MAX_REALTIME_DELIVERIES,
                f"a realtime trial may plan at most {MAX_REALTIME_DELIVERIES} deliveries "
                "(concurrency x seconds x events per second)")


def _check_open_loop(scenarios: list, rate: int, seconds: int, dataset: int) -> None:
    """The limits of the reused research k6 path (read_bench.plan and extend_plan)."""
    require(rate in read_bench.RATES, f"rate must be one of {list(read_bench.RATES)}")
    require(10 <= seconds <= 45, "the rate model needs a duration of 10 to 45 seconds")
    require(dataset in (10000, 100000), "the rate model needs a 10000 or 100000 dataset")
    if "mixed_80_20" in scenarios:
        require(rate == 10 and seconds <= 15,
                "the rate model runs mixed_80_20 only at rate 10 for 10 to 15 seconds")


def _model(cfg: dict, profile: str, scenarios: list, overrides: dict, dataset: int) -> dict:
    requests, rate = overrides.get("requests"), overrides.get("rate")
    duration = overrides.get("duration")
    require(sum(v is not None for v in (requests, rate, duration)) <= 1
            or (requests is None and rate is not None and duration is not None),
            "choose one workload model: --duration, --requests or --rate")
    model = "count" if requests is not None else "rate" if rate is not None else "duration"
    unsupported = [s for s in scenarios if model not in cfg["scenarios"][s]["models"]]
    require(not unsupported, f"the {model} model is not supported by: {', '.join(unsupported)}")
    seconds = 0
    if model != "count":
        seconds = positive_int(duration if duration is not None
                               else cfg["profiles"][profile]["duration_seconds"], "duration")
        require(seconds <= cfg["extended_limits"]["max_duration_seconds"], "duration too long")
    if model == "rate":
        _check_open_loop(scenarios, rate, seconds, dataset)
    return {"model": model, "duration_seconds": seconds,
            "requests": positive_int(requests, "requests") if requests is not None else 0,
            "rate": positive_int(rate, "rate") if rate is not None else 0}


def _trials(cfg: dict, selected: dict, arms: dict | None) -> list[dict]:
    levels = list(enumerate(selected["concurrency"]))
    ordered = []
    for repetition in range(1, selected["repetitions"] + 1):
        # Even repetitions go down the concurrency levels, so drift is not confounded with them.
        sequence = levels if repetition % 2 else levels[::-1]
        for position, scenario in enumerate(selected["scenarios"]):
            for level, concurrency in sequence:
                # ABBA: the first arm alternates between neighbouring cells and between
                # repetitions of the same cell, so run order is never confounded with the revision.
                parity = (position * len(levels) + level + repetition - 1) % 2
                names = (None,) if not arms else (ARMS if parity == 0 else ARMS[::-1])
                ordered.extend(((scenario, concurrency, repetition), arm) for arm in names)
    trials = []
    for order, ((scenario, concurrency, repetition), arm) in enumerate(ordered, 1):
        spec = cfg["scenarios"][scenario]
        trial = {"trial_id": f"t{order:03d}-{scenario}-c{concurrency}-r{repetition}",
                 "scenario": scenario, "concurrency": concurrency, "repetition": repetition,
                 "order": order, "mutating": spec["mutating"], "app": spec.get("app", "stock")}
        if arm:
            trial["arm"] = arm
        trials.append(trial)
    return trials


def _budget(cfg: dict, profile: str, requested: int | None) -> int:
    """The cap covers the whole run; a comparison shares it between both arms."""
    cap = (cfg["profiles"][profile]["max_measured_seconds"] if profile in FIXED_PROFILES
           else cfg["extended_limits"]["max_measured_seconds"])
    default = cfg["profiles"][profile]["max_measured_seconds"]
    if requested is None:
        return default
    positive_int(requested, "max-measured-seconds")
    require(requested <= cap, f"max-measured-seconds exceeds the {profile} cap of {cap}")
    return requested


def compile_plan(profile: str, *, revision: str | None = None, source_lock: str | None = None,
                 resource_profile: str = "standard", max_measured_seconds: int | None = None,
                 arms: dict | None = None, **overrides: Any) -> dict:
    """Return the validated plan; raise ConfigError instead of trimming anything."""
    cfg = load_config()
    require(profile in cfg["profiles"], "unknown profile")
    require(resource_profile in cfg["resource_profiles"], "unknown resource profile")
    if arms:
        require(set(arms) == set(ARMS), "compare needs a baseline and a candidate revision")
        for name in ARMS:
            check_revision(arms[name], name)
    selected = _selection(cfg, profile, {**overrides, "arms": arms})
    model = _model(cfg, profile, selected["scenarios"], overrides, selected["dataset"])
    if model["model"] == "rate":
        selected = {**selected, "concurrency": _open_loop_concurrency(
            model["rate"], overrides.get("concurrency"))}
    _check_realtime(selected["scenarios"], selected["concurrency"], model["duration_seconds"])
    pin = load_lock(source_lock)["platforms"]["ruxbase"]
    source = {"revision": check_revision(revision) if revision else pin["commit"],
              "locked_revision": pin["commit"]}
    trials = _trials(cfg, selected, arms)
    budget = _budget(cfg, profile, max_measured_seconds)
    measured: int | str = "NOT_MEASURED"
    if model["model"] != "count":
        measured = model["duration_seconds"] * len(trials)
        require(measured <= budget,
                f"measured time {measured}s exceeds the budget of {budget}s"
                + (" for both arms together" if arms else ""))
    # The open-loop path has no warm-up; do not report one.
    warmup = 0 if model["model"] == "rate" else cfg["profiles"][profile]["warmup_seconds"]
    resources = cfg["resource_profiles"][resource_profile]
    return {
        "profile": profile, "workload_contract": cfg["workload_contract"],
        "workloads": selected["scenarios"], "source": source, "arms": arms,
        "dataset": selected["dataset"], "seed": SEED, "concurrency": selected["concurrency"],
        "repetitions": selected["repetitions"], **model, "warmup_seconds": warmup,
        "trials": trials, "trial_count": len(trials), "measured_seconds": measured,
        "total_warmup_seconds": warmup * len(trials), "max_measured_seconds": budget,
        "estimated_setup": dict(SETUP_ESTIMATE),
        "resource_profile_name": resource_profile, "resource_profile": resources,
        "resource_requirements": {
            "cpus": sum(s["cpus"] for s in resources.values()),
            "memory_mib": sum(s["memory_mib"] for s in resources.values()),
        },
        "output_files": list(OUTPUT_FILES), "ranked_ready": False, "production_certified": False,
    }
