#!/usr/bin/env python3
"""Per-second view of one diagnostic run, and a client/server split per request.

Percentiles are nearest-rank (k6's own summary interpolates, so it differs slightly).
"""
import argparse
import gzip
import json
import math
import re
from calendar import timegm
from pathlib import Path
from time import strptime

PING = re.compile(r"^\[(\d+\.\d+)\] .* time=([\d.]+) ms", re.M)


def percentile(values, p):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)] if ordered else None


def point_ms(stamp):
    """k6 RFC 3339 time (any offset, nanoseconds) to Unix milliseconds."""
    head, fraction, zone = re.match(r"([\d\-T:]{19})(?:\.(\d+))?(Z|[+-]\d\d:\d\d)$", stamp).groups()
    offset = 0 if zone == "Z" else (1 if zone[0] == "+" else -1) * (int(zone[1:3]) * 3600 + int(zone[4:]) * 60)
    return (timegm(strptime(head, "%Y-%m-%dT%H:%M:%S")) - offset) * 1000 + int(((fraction or "") + "000")[:3])


def load_points(path):
    with gzip.open(path, "rt") as handle:
        rows = (json.loads(line) for line in handle)
        return [{"metric": r["metric"], "ms": point_ms(r["data"]["time"]), "value": r["data"]["value"],
                 "tags": r["data"].get("tags") or {}} for r in rows if r.get("type") == "Point"]


def per_second(points, start_ms, seconds):
    """Buckets are (start, end] because the schedule's last offer lands on the end.

    Anything completing after the window is counted in the final second.
    """
    def bucket(ms):
        return min(seconds - 1, max(0, math.ceil((ms - start_ms) / 1000) - 1))

    buckets = [[] for _ in range(seconds)]
    for p in points:
        at = p["value"] if p["metric"] == "diag_iteration_start_ms" else p["ms"]
        if at > start_ms:
            buckets[bucket(at)].append(p)
    out, initialized, used = [], 0, set()
    for second, inside in enumerate(buckets):
        by = lambda name: [p for p in inside if p["metric"] == name]
        own = lambda name: [p["value"] for p in by(name) if "i" in p["tags"]]
        starts = by("diag_iteration_start_ms")
        used |= {p["tags"].get("vu") for p in starts}
        initialized = max([initialized, *(int(p["value"]) for p in by("vus_max"))])
        dropped = int(sum(p["value"] for p in by("dropped_iterations")))
        durations = own("http_req_duration")
        out.append({"second": second, "offered": len(starts) + dropped,
                    "completed": int(sum(p["value"] for p in by("iterations"))), "dropped": dropped,
                    "active_vus_max": max([int(p["value"]) for p in by("vus")], default=None),
                    "initialized_vus": initialized, "distinct_vus_used_so_far": len(used),
                    "duration_p50_ms": percentile(durations, 50), "duration_p95_ms": percentile(durations, 95),
                    "duration_max_ms": max(durations, default=None),
                    "waiting_p95_ms": percentile(own("http_req_waiting"), 95),
                    "connecting_max_ms": max(own("http_req_connecting"), default=None),
                    "blocked_max_ms": max(own("http_req_blocked"), default=None),
                    "receiving_max_ms": max(own("http_req_receiving"), default=None)})
    return out


def join(points, server_rows, record_paths):
    """Match each measured request to the server's log row for the same record and time."""
    found = {}
    for p in points:
        if "i" in p["tags"]:
            found.setdefault(int(p["tags"]["i"]), {})[p["metric"]] = p["value"]
    successes = {}
    for row in server_rows:
        if row["status"] == 200:
            successes.setdefault(row["path"], []).append(row)
    out = []
    for i, values in sorted(found.items()):
        start, duration = values.get("diag_iteration_start_ms"), values.get("http_req_duration")
        rows = successes.get(record_paths[i % len(record_paths)], [])
        if start is None or duration is None or not rows:
            continue
        server = min(rows, key=lambda r: abs(r["end_ms"] - (start + duration)))
        out.append({"i": i, "start_ms": int(start), "duration_ms": duration,
                    "waiting_ms": values["http_req_waiting"], "server_ms": server["exec_ms"],
                    "outside_server_ms": values["http_req_waiting"] - server["exec_ms"]})
    return out


def parse_ping(text):
    return [(round(float(at) * 1000), float(rtt)) for at, rtt in PING.findall(text)]


def summarise(run_dir, server_log, ping_file, seconds=10):
    workload = run_dir / "workload"
    summary = json.loads((workload / "trial-1.json").read_text())
    start = summary["scenario_start_ms"]
    plan = json.loads((workload / "plan.json").read_text())
    points = load_points(workload / "k6-samples.json.gz")
    server = [json.loads(line) for line in Path(server_log).read_text().splitlines()]
    rows = join(points, server, [record["path"] for record in plan["records"]])
    pings = [(at, rtt) for at, rtt in parse_ping(Path(ping_file).read_text())
             if start <= at < start + seconds * 1000]
    spread = lambda values: {f"p{p}": percentile(values, p) for p in (50, 95, 99)} | {"max": max(values, default=None)}
    slow = [r for r in rows if r["duration_ms"] > 20]
    return {"summary": {k: summary[k] for k in ("valid", "invalid", "dropped", "within_slo", "latency_ms")},
            "start_ms": start, "joined_requests": len(rows),
            "client_duration_ms": spread([r["duration_ms"] for r in rows]),
            "server_exec_ms": spread([r["server_ms"] for r in rows]),
            "outside_server_ms": spread([r["outside_server_ms"] for r in rows]),
            "slow_over_20ms": {"total": len(slow),
                               "server_over_20ms": sum(r["server_ms"] > 20 for r in slow),
                               "server_under_half_of_duration": sum(r["server_ms"] < r["duration_ms"] / 2 for r in slow)},
            "ping_rtt_ms": spread([rtt for _, rtt in pings]) | {"samples": len(pings)},
            "per_second": per_second(points, start, seconds)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("run-dir", "server-log", "ping"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(summarise(Path(args.run_dir), args.server_log, args.ping), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
