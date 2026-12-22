"""Paired baseline/candidate comparison on one host.

Verdicts are threshold rules over paired repetitions, not statistical proof.
"""
import copy

from singlehost.stats import (NOT_MEASURED, OFFERED_BOUND, cell_throughput_kind, is_number, summarize,
                              throughput)

ARMS = ("baseline", "candidate")
MINIMUM_PAIRS = 3
DEFAULT_THRESHOLDS = {"throughput_pct": 5, "latency_pct": 10}
STATEMENT = ("Diagnostic comparison of paired repetitions on one host. Verdicts are fixed threshold rules, "
             "not statistical proof, and do not generalise to other hardware or workloads.")
CORRECTNESS_FIELDS = ("incorrect_bodies", "semantic_failures", "unexpected_authz")
ERROR_FIELDS = ("http_errors", "timeouts", "transport_errors", "dropped")
IDENTITY_FIELDS = ("dataset", "post_count", "fixture_digest", "duration_ms", "warmup_ms",
                   "limits", "resource_profile", "environment")


def build_order(trials, repetitions):
    """Predeclare the run order: each trial's two arms run back to back, and which arm goes first
    alternates between repetitions (ABBA) and between neighbouring trials."""
    if not trials or type(repetitions) is not int or repetitions < 1:
        raise ValueError("trials and a positive repetition count are required")
    order = []
    for repetition in range(1, repetitions + 1):
        for position, trial in enumerate(trials):
            arms = ARMS if (repetition + position) % 2 else ARMS[::-1]
            order += [{"order": len(order) + 1 + offset, "repetition": repetition, "arm": arm,
                       "trial": copy.deepcopy(trial)} for offset, arm in enumerate(arms)]
    return order


def _latency(name):
    def read(row):
        value = (row.get("latency") or {}).get(name)
        return value if is_number(value) else NOT_MEASURED
    return read


PERFORMANCE = {"throughput": (throughput, "throughput_pct", 1), "p50_us": (_latency("p50_us"), "latency_pct", -1),
               "p95_us": (_latency("p95_us"), "latency_pct", -1), "p99_us": (_latency("p99_us"), "latency_pct", -1)}


def _service_value(service, field):
    return lambda resource: resource.get("services", {}).get(service, {}).get(field, NOT_MEASURED)


RESOURCES = {"cpu_us_per_valid_op": lambda r: r.get("cpu_us_per_valid_op", NOT_MEASURED),
             "app_memory_bytes": _service_value("app", "memory_current_max"),
             "postgres_memory_bytes": _service_value("postgres", "memory_current_max")}


def _percent(baseline, candidate):
    if baseline == candidate:
        return 0.0
    return round((candidate - baseline) / baseline * 100, 3) if baseline else NOT_MEASURED


def _metric(pairs, read):
    values = [(read(b), read(c)) for b, c in pairs]
    complete = [(b, c) for b, c in values if is_number(b) and is_number(c)]
    baseline, candidate = summarize(b for b, _ in values), summarize(c for _, c in values)
    result = {"baseline": baseline, "candidate": candidate, "pairs": len(complete),
              "paired_differences_absolute": [round(c - b, 3) for b, c in complete],
              "paired_differences_pct": [_percent(b, c) for b, c in complete],
              "change_absolute": NOT_MEASURED, "change_pct": NOT_MEASURED}
    if NOT_MEASURED in (baseline, candidate):
        return result
    return {**result, "change_absolute": round(candidate["median"] - baseline["median"], 3),
            "change_pct": _percent(baseline["median"], candidate["median"])}


def _metric_verdict(metric, threshold, direction):
    differences = metric["paired_differences_pct"]
    if len(differences) < MINIMUM_PAIRS or not all(is_number(d) for d in differences):
        return "INSUFFICIENT_DATA"
    # Every pair inside the threshold is no change, even when the signs differ.
    if all(abs(d) <= threshold for d in differences):
        return "NO_CHANGE"
    mixed_signs = min(differences) < 0 < max(differences)
    if mixed_signs or max(differences) - min(differences) > threshold:
        return "UNSTABLE"
    middle = summarize(differences)["median"]
    if abs(middle) <= threshold:
        return "UNSTABLE"
    return "IMPROVEMENT" if middle * direction > 0 else "REGRESSION"


def _performance(pairs, thresholds):
    metrics = {}
    for name, (read, threshold_name, direction) in PERFORMANCE.items():
        metric, threshold = _metric(pairs, read), thresholds[threshold_name]
        differences = metric["paired_differences_pct"]
        within = bool(differences) and all(is_number(d) and abs(d) <= threshold for d in differences)
        metrics[name] = {**metric, "threshold_pct": threshold, "within_threshold": within,
                         "verdict": _metric_verdict(metric, threshold, direction)}
    return metrics


def _mismatches(arms, environments):
    """Names of recorded identity fields that differ inside the cell."""
    rows = arms["baseline"] + arms["candidate"]
    names = [name for name in IDENTITY_FIELDS if any(r.get(name) != rows[0].get(name) for r in rows)]
    if environments and environments.get("baseline") != environments.get("candidate"):
        names = [*names, "environment"]
    return [f"mismatched {name}" for name in dict.fromkeys(names)]


def _count(row, field):
    return row[field] if is_number(row.get(field)) else 0


def _confounders(rows, resources):
    found = [f"{field} present" for field in ERROR_FIELDS if any(_count(r, field) for r in rows)]
    found += [f"trial {status}" for status in ("INVALID", "FAILED", "TIMEOUT", "UNSUPPORTED")
              if any(r["status"] == status for r in rows)]
    saturation = [resources.get(r["trial_id"], {}).get("generator_saturated", NOT_MEASURED) for r in rows]
    if True in saturation:
        found.append("load generator saturated")
    if NOT_MEASURED in saturation:
        found.append("load generator saturation not measured")
    for service in ("app", "postgres"):
        read = _service_value(service, "cpu_throttled_us")
        throttled = [read(resources.get(r["trial_id"], {})) for r in rows]
        if any(is_number(value) and value > 0 for value in throttled):
            found.append(f"{service} CPU throttled")
    return found


def _latency_samples(pairs):
    """The smallest sample count behind any compared percentile."""
    counts = [_latency("count")(row) for pair in pairs for row in pair]
    return min(counts) if counts and all(is_number(count) for count in counts) else NOT_MEASURED


def _overall(metrics):
    verdicts = {metric["verdict"] for metric in metrics.values()}
    for verdict in ("REGRESSION", "UNSTABLE", "INSUFFICIENT_DATA", "IMPROVEMENT"):
        if verdict in verdicts:
            return verdict
    return "NO_CHANGE"


def _cell(identity, rows, resources, thresholds, environments):
    arms = {arm: [r for r in rows if r["arm"] == arm] for arm in ARMS}
    keys = [(r["arm"], r.get("repetition")) for r in rows]
    valid = {key: r for key, r in zip(keys, rows) if r["status"] == "VALID"}
    repetitions = sorted({key[1] for key in valid if all((arm, key[1]) in valid for arm in ARMS)})
    pairs = [(valid["baseline", n], valid["candidate", n]) for n in repetitions]
    metrics = _performance(pairs, thresholds)
    resource_pairs = [tuple(resources.get(r["trial_id"], {}) for r in pair) for pair in pairs]
    correct = not any(_count(r, field) for r in rows for field in CORRECTNESS_FIELDS)
    duplicated = len(set(keys)) != len(keys)
    mismatched = _mismatches(arms, environments)
    confounders = [f"missing {arm} trials" for arm in ARMS if not arms[arm]] + mismatched
    confounders += ["duplicate trials"] if duplicated else []
    confounders += [] if correct else ["incorrect results"]
    confounders += _confounders(rows, resources)
    kind = cell_throughput_kind(rows)
    confounders += ["throughput bounded by the offered rate"] if kind == OFFERED_BOUND else []
    if len(pairs) < MINIMUM_PAIRS:
        confounders.append(f"fewer than {MINIMUM_PAIRS} valid pairs")
    broken = any(r["status"] != "VALID" for r in rows) or "load generator saturated" in confounders
    if not correct or duplicated or mismatched:
        verdict = "INVALID"
    elif len(pairs) < MINIMUM_PAIRS:
        verdict = "INSUFFICIENT_DATA"
    else:
        verdict = "INVALID" if broken else _overall(metrics)
    return {**identity, "verdict": verdict, "valid_pairs": len(pairs), "correct": correct,
            "throughput_kind": kind, "latency_samples": _latency_samples(pairs),
            "confounders": confounders, "metrics": metrics,
            "resources": {name: _metric(resource_pairs, read) for name, read in RESOURCES.items()}}


def compare(measurements, resources, thresholds=None, environments=None):
    """Compare matched cells (scenario, model, concurrency).

    `environments` optionally maps each arm to its recorded environment when they were captured
    separately. The input rows are not modified.
    """
    thresholds = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    if set(thresholds) != set(DEFAULT_THRESHOLDS) or not all(is_number(t) and t > 0 for t in thresholds.values()):
        raise ValueError("thresholds must be positive throughput_pct and latency_pct values")
    if any(r.get("arm") not in ARMS for r in measurements):
        raise ValueError("every compared measurement needs a baseline or candidate arm")
    by_trial = {r["trial_id"]: r for r in resources}
    cells = {}
    for row in measurements:
        key = (row["scenario"], row.get("model"), row.get("concurrency"))
        cells.setdefault(key, []).append(row)
    return {"schema": 1, "thresholds": thresholds, "minimum_pairs": MINIMUM_PAIRS, "statement": STATEMENT,
            "cells": [_cell(dict(zip(("scenario", "model", "concurrency"), key)), rows, by_trial, thresholds,
                            environments) for key, rows in cells.items()]}
