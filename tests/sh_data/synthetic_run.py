"""Write a deterministic synthetic run directory. The numbers are invented and describe no real system."""
import json
from pathlib import Path
import random

from singlehost.stats import NOT_MEASURED, histogram_percentile, loghist_index, merge_histograms

START_MS = 1_800_000_000_000
MIB = 1024 ** 2
# scenario: (operations per second at 10 clients, median latency in us, app CPU us/op, PostgreSQL CPU us/op)
WORKLOADS = {"read_one": (5200, 1700, 190, 95), "list": (2300, 4100, 420, 310),
             "create": (1500, 6200, 380, 460), "patch": (1350, 7000, 400, 480)}
SECONDS = 5
HISTOGRAM_SAMPLES = 400


def _latency(rng, center, count):
    values = [max(1, round(rng.lognormvariate(0, 0.35) * center)) for _ in range(HISTOGRAM_SAMPLES)]
    share, extra = divmod(count, HISTOGRAM_SAMPLES)
    counts = {}
    for position, value in enumerate(values):
        index = loghist_index(value)
        counts[index] = counts.get(index, 0) + share + (position < extra)
    histogram = merge_histograms([{"scheme": "loghist-v1", "sub_bits": 6,
                                   "buckets": [[i, c] for i, c in counts.items()]}])
    percentiles = {f"{name}_us": histogram_percentile(histogram, q)
                   for name, q in (("p50", 0.5), ("p90", 0.9), ("p95", 0.95), ("p99", 0.99))}
    return {"count": count, "min_us": min(values), "max_us": max(values),
            "mean_us": round(sum(values) / len(values)), **percentiles, "p999_us": None}, histogram


def measurement(rng, order, scenario, concurrency, repetition, arm=None, speed=1.0):
    rate, latency, *_ = WORKLOADS.get(scenario, (400, 9000, 0, 0))
    scale = {10: 1, 50: 1.9, 100: 2.2, 200: 2.3}[concurrency]
    operations = round(rate * scale * speed * SECONDS * rng.uniform(0.985, 1.015))
    summary, histogram = _latency(rng, latency * concurrency / 10 / scale / speed, operations)
    started = START_MS + order * 10_000
    row = {"schema": 1, "trial_id": f"t{order:03d}-{scenario}-c{concurrency}-r{repetition}", "scenario": scenario,
           "model": "duration", "concurrency": concurrency, "started_unix_ms": started,
           "ended_unix_ms": started + SECONDS * 1000, "elapsed_ns": SECONDS * 10 ** 9, "attempted": operations,
           "completed": operations, "successful": operations, "valid_ops": operations, "http_errors": 0,
           "timeouts": 0, "transport_errors": 0, "semantic_failures": 0, "incorrect_bodies": 0,
           "unexpected_authz": 0, "dropped": 0, "status_counts": {"200": operations}, "latency": summary,
           "histogram": histogram, "generator": {"cpu_us": operations * 60, "workers": concurrency},
           "capacity_exhausted": False, "error_samples": [], "repetition": repetition, "order": order,
           "status": "VALID", "reasons": [], "warmup": "read_only", "restored": True}
    if scenario == "realtime":
        row["throughput_kind"] = "offered_bound"
        row["realtime"] = {"clients": concurrency, "connected": concurrency, "subscribe_latency": summary,
                           "events": 200, "expected": operations + 6, "delivered": operations, "missing": 6,
                           "duplicates": 0, "unexpected": 0, "reconnects": 0, "recovered": 0, "backlog_max": 3}
    return {**row, "arm": arm, "revision": ("b" if arm == "baseline" else "c") * 40} if arm else row


def resource(rng, row):
    operations = row["valid_ops"]
    _, _, app, postgres = WORKLOADS.get(row["scenario"], (0, 0, 700, 300))

    def service(cost, memory):
        used = round(operations * cost * rng.uniform(0.97, 1.03))
        resident = round((memory + row["concurrency"] * 0.4) * MIB * rng.uniform(0.98, 1.02))
        return {"cpu_us": used, "cpu_throttled_us": 0, "memory_current_max": resident, "memory_peak": resident + MIB,
                "anon_max": resident // 2, "file_max": resident // 4, "io_read_bytes": 0,
                "io_write_bytes": operations * 300}
    services = {"app": service(app, 140), "postgres": service(postgres, 610), "loadgen": service(60, 40)}
    server = services["app"]["cpu_us"] + services["postgres"]["cpu_us"]
    return {"trial_id": row["trial_id"],
            "window": {"start_unix_ms": row["started_unix_ms"], "end_unix_ms": row["ended_unix_ms"]},
            "interval": {"start_unix_ms": row["started_unix_ms"] - 150, "end_unix_ms": row["ended_unix_ms"] + 350},
            "services": services,
            "postgres": {"wal_bytes": operations * 210, "checkpoints": 0, "database_bytes": 96 * MIB,
                         "active_connections_max": 8, "replication_lag_bytes_max": NOT_MEASURED},
            "host": {"steal_us": 0}, "cpu_us_per_valid_op": round(server / operations, 3),
            "generator_saturated": False, "samples": 5, "notes": []}


def _manifest(arms, rows):
    source = {"revision": "c" * 40, "tree": "d" * 40}
    if arms:
        source = {"baseline": {"revision": "b" * 40, "tree": "a" * 40}, "candidate": source}
    trials = [{key: row[key] for key in ("trial_id", "scenario", "concurrency", "repetition", "order")} for row in rows]
    plan = {"trials": trials, "trial_count": len(trials)}
    return {"schema": 1, "run_id": "synthetic-example", "profile": "synthetic", "status": "COMPLETE",
            "ranked_ready": False, "production_certified": False, "workload_contract": "single-host-v1",
            "source": source,
            "dataset": {"posts": 10000, "seed": 42, "fixture_digest": "e" * 64, "snapshot_digest": "f" * 64},
            "resource_profile": {"app": {"cpus": 2, "memory_mib": 2048}}, "plan": plan,
            "timings": {"build_seconds": 90, "provision_seconds": 30, "measured_seconds": 180,
                        "total_seconds": 420, "snapshot_reused": False}}


def _environment():
    limits = {name: {"cpus": cpus, "memory_bytes": memory * MIB, "swap_bytes": 0, "verified": True}
              for name, cpus, memory in (("app", 2, 2048), ("postgres", 3, 4096), ("loadgen", 2, 2048))}
    return {"arch": "x86_64", "kernel_release": "6.12.0-synthetic", "docker_version": "29.1.0", "cpus": 8,
            "memory_bytes": 16 * 1024 ** 3, "disk_type": "UNKNOWN", "emulated": False,
            "images": {name: "sha256:" + "a" * 64 for name in limits}, "limits": limits, "postgres_version": "18.1"}


def write_run(directory, arms=False, repetitions=3, realtime=True, concurrency=(10, 50, 100)):
    rng, directory = random.Random(7), Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    rows, order = [], 0
    for repetition in range(1, repetitions + 1):
        for scenario in WORKLOADS:
            for level in concurrency:
                for arm in ("baseline", "candidate") if arms else (None,):
                    order += 1
                    speed = {"list": 0.82, "read_one": 1.12}.get(scenario, 1.0) if arm == "candidate" else 1.0
                    rows.append(measurement(rng, order, scenario, level, repetition, arm, speed))
        if realtime and not arms:
            order += 1
            rows.append(measurement(rng, order, "realtime", 10, repetition))
    resources = [resource(rng, row) for row in rows]
    documents = {"manifest.json": _manifest(arms, rows), "environment.json": _environment(),
                 "validation.json": {"status": "PASS", "checks": {"rules_owner": {"status": "PASS", "detail": ""}}}}
    for name, value in documents.items():
        (directory / name).write_text(json.dumps(value, indent=2), encoding="utf-8")
    for name, lines in (("measurements.jsonl", rows), ("resources.jsonl", resources)):
        (directory / name).write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return directory
