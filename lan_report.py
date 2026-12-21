"""Report helpers for the local-LAN campaign: per-trial server metrics and cell comparison.

Pure functions. Inputs are the campaign's per-trial records and the aligned 1 Hz cgroup samples.
"""
import statistics


REPETITION_COUNT = 3


def _in_window(rows, window):
    return [r for r in rows if window["start_unix_ms"] <= r["wall_ms"] <= window["end_unix_ms"]]


def _container_delta(rows, window):
    inside = sorted(_in_window(rows, window), key=lambda r: r["wall_ms"])
    if len(inside) < 2:
        raise ValueError("no samples inside the measured window for this container")
    first, last = inside[0], inside[-1]
    seconds = (last["wall_ms"] - first["wall_ms"]) / 1000
    if seconds <= 0:
        raise ValueError("degenerate sample window")
    return {
        "cpu_seconds": (last["cpu_usage_usec"] - first["cpu_usage_usec"]) / 1_000_000,
        "cpu_cores": (last["cpu_usage_usec"] - first["cpu_usage_usec"]) / 1_000_000 / seconds,
        "iops": ((last["io_rios"] + last["io_wios"]) - (first["io_rios"] + first["io_wios"])) / seconds,
        "memory_peak_bytes": max(r["memory_current"] for r in inside),
        "seconds": seconds,
    }


def window_metrics(samples, window, app_prefix, postgres_prefix, valid_requests):
    """Server CPU, IOPS and memory over the measured window, with counters interpolated exactly
    at the window edges (CPU per success therefore spans the full request window)."""
    if not samples:
        raise ValueError("no samples for this trial")
    start, end = window["start_unix_ms"], window["end_unix_ms"]
    seconds = (end - start) / 1000
    result = {}
    for name, prefix in (("app", app_prefix), ("postgres", postgres_prefix)):
        rows = [r for r in samples if r["container"] == prefix]
        cpu_usec = counter_delta(rows, start, end, "cpu_usage_usec")
        io_ops = counter_delta(rows, start, end, "io_rios") + counter_delta(rows, start, end, "io_wios")
        inside = [r["memory_current"] for r in rows if start <= r["wall_ms"] <= end]
        if not inside:
            raise ValueError("no samples inside the measured window")
        result[f"{name}_cpu_cores"] = cpu_usec / 1_000_000 / seconds
        result[f"{name}_cpu_seconds"] = cpu_usec / 1_000_000
        result[f"{name}_iops"] = io_ops / seconds
        result[f"{name}_memory_start_bytes"] = _value_at_start(rows, start)
        result[f"{name}_memory_window_max_bytes"] = max(inside)
        result[f"{name}_memory_window_median_bytes"] = statistics.median(inside)
    total_cpu_s = result["app_cpu_seconds"] + result["postgres_cpu_seconds"]
    result["cpu_seconds_per_success"] = total_cpu_s / valid_requests if valid_requests else None
    return result


def _value_at_start(rows, start):
    before = [r for r in rows if r["wall_ms"] <= start]
    return (before[-1] if before else min(rows, key=lambda r: r["wall_ms"]))["memory_current"]


def compare(values):
    """Median, range and percent change for one matched cell (baseline vs candidate)."""
    for revision in ("baseline", "candidate"):
        if len(values[revision]) != REPETITION_COUNT:
            raise ValueError("each cell needs three repetitions per revision")
    summary = {}
    for revision in ("baseline", "candidate"):
        series = values[revision]
        summary[revision] = {"median": statistics.median(series), "range": [min(series), max(series)],
                             "values": list(series)}
    base = summary["baseline"]["median"]
    cand = summary["candidate"]["median"]
    summary["change_percent"] = (cand - base) / base * 100 if base else None
    return summary


def counter_delta(rows, start_ms, end_ms, field):
    """Growth of a cumulative counter over [start_ms, end_ms], linearly interpolated at both ends.

    Rows are 1 Hz samples of one container. Interpolation makes the delta span exactly the
    window, instead of the whole-tick span that undercounts by one tick.
    """
    ordered = sorted(rows, key=lambda r: r["wall_ms"])
    if not ordered or start_ms < ordered[0]["wall_ms"] or end_ms > ordered[-1]["wall_ms"]:
        raise ValueError("window is outside the sampled range")

    def value_at(t):
        for lo, hi in zip(ordered, ordered[1:]):
            if lo["wall_ms"] <= t <= hi["wall_ms"]:
                span = hi["wall_ms"] - lo["wall_ms"]
                frac = 0.0 if span == 0 else (t - lo["wall_ms"]) / span
                return lo[field] + frac * (hi[field] - lo[field])
        raise ValueError("window is outside the sampled range")

    return value_at(end_ms) - value_at(start_ms)
