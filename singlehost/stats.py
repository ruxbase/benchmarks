"""Statistics for repeated diagnostic trials.

Repetitions are summarised by median, minimum, maximum and spread. Percentiles of separate trials
are never averaged: pooled percentiles come only from merged `loghist-v1` histograms.

`loghist-v1` bucket index for a value v in whole microseconds, with 64 sub-buckets per power of two:
  v < 64            index = v
  otherwise         shift = floor(log2 v) - 6;  index = 64 * shift + (v >> shift)
so buckets 64..127 hold 64..127 exactly, 128..191 hold 128..255 two values at a time, and so on.
A bucket's upper bound is the largest whole microsecond it can hold.
"""
import math
import statistics

NOT_MEASURED = "NOT_MEASURED"
SCHEME = "loghist-v1"
SUB_BITS = 6
SUB_BUCKETS = 1 << SUB_BITS
CLOSED_LOOP, OFFERED_BOUND = "closed_loop", "offered_bound"


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def summarize(values):
    """Median, range and spread of repeated values; missing repetitions are counted, not zeroed."""
    values = list(values)
    measured = [value for value in values if is_number(value)]
    if not measured:
        return NOT_MEASURED
    median, low, high = statistics.median(measured), min(measured), max(measured)
    return {"n": len(measured), "missing": len(values) - len(measured), "median": median, "min": low,
            "max": high, "spread_pct": round((high - low) / median * 100, 3) if median > 0 else NOT_MEASURED}


def loghist_index(value_us):
    if type(value_us) is not int or value_us < 0:
        raise ValueError("histogram values are non-negative whole microseconds")
    if value_us < SUB_BUCKETS:
        return value_us
    shift = value_us.bit_length() - 1 - SUB_BITS
    return SUB_BUCKETS * shift + (value_us >> shift)


def loghist_upper(index):
    if type(index) is not int or index < 0:
        raise ValueError("invalid histogram bucket index")
    if index < 2 * SUB_BUCKETS:
        return index
    shift = index // SUB_BUCKETS - 1
    return ((index - SUB_BUCKETS * shift + 1) << shift) - 1


def _buckets(histogram):
    if not isinstance(histogram, dict) or histogram.get("scheme") != SCHEME or histogram.get("sub_bits") != SUB_BITS:
        raise ValueError("unsupported histogram scheme")
    buckets = histogram.get("buckets")
    valid = isinstance(buckets, list) and all(
        isinstance(b, list) and len(b) == 2 and all(type(v) is int and v >= 0 for v in b) for b in buckets)
    if not valid or len({index for index, _ in buckets}) != len(buckets):
        raise ValueError("malformed histogram buckets")
    return buckets


def merge_histograms(histograms):
    counts = {}
    for histogram in histograms:
        for index, count in _buckets(histogram):
            counts[index] = counts.get(index, 0) + count
    return {"scheme": SCHEME, "sub_bits": SUB_BITS,
            "buckets": [[index, counts[index]] for index in sorted(counts) if counts[index]]}


def histogram_count(histogram):
    return sum(count for _, count in _buckets(histogram))


def histogram_percentile(histogram, quantile):
    """Upper bound of the bucket holding the ceil(quantile * n)-th smallest value; None when empty."""
    if not is_number(quantile) or not 0 < quantile <= 1:
        raise ValueError("quantile must be in (0, 1]")
    total = histogram_count(histogram)
    if total == 0:
        return None
    # Same floating-point expression as loadgen/histogram.go, so both sides pick the same rank.
    rank = max(1, math.ceil(quantile * total))
    seen = 0
    for index, count in sorted(_buckets(histogram)):
        seen += count
        if seen >= rank:
            return loghist_upper(index)
    raise AssertionError("unreachable: rank never exceeds the total")


def throughput(row):
    """Valid operations per second of measured time."""
    elapsed = row.get("elapsed_ns")
    if not is_number(elapsed) or elapsed <= 0 or not is_number(row.get("valid_ops")):
        return NOT_MEASURED
    return round(row["valid_ops"] / (elapsed / 1e9), 3)


def throughput_kind(row):
    """OFFERED_BOUND when the load was offered at a fixed rate, so throughput cannot show capacity."""
    if row.get("throughput_kind") == OFFERED_BOUND or row.get("model") == "rate" or "realtime" in row:
        return OFFERED_BOUND
    return NOT_MEASURED if throughput(row) == NOT_MEASURED else CLOSED_LOOP


def cell_throughput_kind(rows):
    kinds = {throughput_kind(row) for row in rows}
    return next((kind for kind in (OFFERED_BOUND, CLOSED_LOOP) if kind in kinds), NOT_MEASURED)


def _leaf(value, *path):
    for name in path:
        value = value.get(name) if isinstance(value, dict) else None
    return value if is_number(value) else NOT_MEASURED


def _per_operation(row, resource, service):
    used, operations = _leaf(resource, "services", service, "cpu_us"), row.get("valid_ops")
    return round(used / operations, 3) if is_number(used) and is_number(operations) and operations else NOT_MEASURED


SLOW_OPERATION_US = 1_500_000


def _slow_operations(row):
    """Operations of 1.5 s or more, such as the engine's 2 s realtime release wait."""
    histogram = row.get("histogram")
    if not histogram:
        return NOT_MEASURED
    first = loghist_index(SLOW_OPERATION_US)
    return sum(count for index, count in histogram["buckets"] if index >= first)


def trial_metrics(row, resource):
    """Every reported number of one trial, read from its raw measurement and resource rows."""
    return {
        "throughput": throughput(row),
        **{name: _leaf(row, "latency", name) for name in ("p50_us", "p90_us", "p95_us", "p99_us", "p999_us")},
        "latency_count": _leaf(row, "latency", "count"),
        "slow_ops_1500ms": _slow_operations(row),
        "cpu_us_per_valid_op": _leaf(resource, "cpu_us_per_valid_op"),
        "app_cpu_us_per_valid_op": _per_operation(row, resource, "app"),
        "postgres_cpu_us_per_valid_op": _per_operation(row, resource, "postgres"),
        "app_memory_bytes": _leaf(resource, "services", "app", "memory_current_max"),
        "postgres_memory_bytes": _leaf(resource, "services", "postgres", "memory_current_max"),
        "wal_bytes": _leaf(resource, "postgres", "wal_bytes"),
    }


REALTIME_COUNTS = ("events", "expected", "delivered", "missing", "duplicates", "unexpected", "reconnects", "recovered")


def _realtime(rows):
    records = [row["realtime"] for row in rows if isinstance(row.get("realtime"), dict)]
    if not records:
        return None
    totals = {name: sum(r[name] for r in records) if all(is_number(r.get(name)) for r in records) else NOT_MEASURED
              for name in REALTIME_COUNTS}
    expected, delivered = totals["expected"], totals["delivered"]
    measured = is_number(expected) and is_number(delivered) and expected > 0
    return {**totals, "delivery_pct": round(delivered / expected * 100, 4) if measured else NOT_MEASURED}


def _pooled_latency(rows):
    histograms = [row["histogram"] for row in rows if row.get("histogram")]
    if not histograms:
        return NOT_MEASURED
    merged = merge_histograms(histograms)
    return {"method": "merged histograms", "count": histogram_count(merged),
            **{f"{name}_us": histogram_percentile(merged, q)
               for name, q in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))}}


CELL_KEYS = ("scenario", "model", "concurrency", "dataset", "arm")


def summarize_cells(measurements, resources, default_dataset):
    """Group repetitions of the same workload. Only VALID trials feed medians; all are counted."""
    by_trial = {r["trial_id"]: r for r in resources}
    groups = {}
    for row in measurements:
        identity = {"dataset": default_dataset, **{k: row[k] for k in CELL_KEYS if row.get(k) is not None}}
        groups.setdefault(tuple(identity.get(k) for k in CELL_KEYS), []).append(row)
    cells = []
    for key, rows in groups.items():
        valid = [row for row in rows if row["status"] == "VALID"]
        metrics = [trial_metrics(row, by_trial.get(row["trial_id"], {})) for row in valid]
        statuses = {s: sum(r["status"] == s for r in rows) for s in sorted({r["status"] for r in rows})}
        cells.append({**dict(zip(CELL_KEYS, key)), "trials": len(rows), "valid_trials": len(valid),
                      "statuses": statuses, "restored_trials": sum(row.get("restored") is True for row in valid),
                      "throughput_kind": cell_throughput_kind(rows),
                      "metrics": {name: summarize(m[name] for m in metrics) for name in trial_metrics({}, {})},
                      "pooled_latency": _pooled_latency(valid), "realtime": _realtime(valid)})
    return cells
