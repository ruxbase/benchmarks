#!/usr/bin/env python3
"""Low-rate, read-only host sampler: CPU, steal, pressure, memory, optional cgroup,
k6 run-queue wait and PostgreSQL activity. Records its own CPU time at the end.
"""
import argparse
import json
import os
import subprocess
import time
from pathlib import Path

INTERVAL_SECONDS = 0.25
MAX_SECONDS = 90
PG_QUERY = (
    "select 'act', (extract(epoch from clock_timestamp())*1000)::bigint, coalesce(state,'-'), "
    "coalesce(wait_event_type,'-'), coalesce(wait_event,'-'), count(*), "
    "coalesce(max(extract(epoch from clock_timestamp()-query_start)*1000) filter (where state='active'),0)::int "
    "from pg_stat_activity where datname=current_database() and pid<>pg_backend_pid() group by 3,4,5;\n"
    "select 'db', (extract(epoch from clock_timestamp())*1000)::bigint, numbackends, xact_commit, "
    "blks_hit, blks_read, tup_returned from pg_stat_database where datname=current_database();\n")


def cpu_ticks(text):
    fields = [int(x) for x in next(l for l in text.splitlines() if l.startswith("cpu ")).split()[1:9]]
    return {"total": sum(fields), "idle": fields[3], "iowait": fields[4], "steal": fields[7]}


def pressure(text):
    return {f"{line.split()[0]}_us": int(line.rsplit("total=", 1)[1]) for line in text.splitlines() if line}


def flat(text):
    return {key: int(value) for key, value in (line.split() for line in text.splitlines() if line)}


def read(path):
    return Path(path).read_text()


def process_times(name):
    """CPU ticks and run-queue wait summed over the threads of processes named `name`."""
    total = {"cpu_ticks": 0, "runqueue_wait_ns": 0, "threads": 0}
    for entry in Path("/proc").iterdir():
        try:
            if not entry.name.isdigit() or read(entry / "comm").strip() != name:
                continue
            for task in (entry / "task").iterdir():
                stat = read(task / "stat").rsplit(")", 1)[1].split()
                total["cpu_ticks"] += int(stat[11]) + int(stat[12])
                total["runqueue_wait_ns"] += int(read(task / "schedstat").split()[1])
                total["threads"] += 1
        except OSError:
            continue
    return total


def sample(cgroup, process):
    memory = dict(line.split(":", 1) for line in read("/proc/meminfo").splitlines())
    row = {"wall_ms": int(time.time() * 1000), "cpu": cpu_ticks(read("/proc/stat")),
           "mem_available_kb": int(memory["MemAvailable"].split()[0]),
           "pressure": {k: pressure(read(f"/proc/pressure/{k}")) for k in ("cpu", "io", "memory")}}
    if cgroup:
        row["cgroup"] = {"cpu": flat(read(cgroup / "cpu.stat")),
                         "memory_bytes": int(read(cgroup / "memory.current")),
                         "pressure": {k: pressure(read(cgroup / f"{k}.pressure")) for k in ("cpu", "io", "memory")}}
    if process:
        row["process"] = process_times(process)
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", required=True)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--cgroup")
    parser.add_argument("--process")
    parser.add_argument("--pg-container")
    parser.add_argument("--pg-user", default="bench_owner")
    parser.add_argument("--pg-database", default="ruxbase")
    args = parser.parse_args(argv)
    if not 1 <= args.seconds <= MAX_SECONDS:
        raise SystemExit("sampling duration must be 1..90 seconds")
    cgroup = Path(args.cgroup) if args.cgroup else None
    psql, pg_log = None, None
    if args.pg_container:
        pg_log = open(args.out + ".pg", "x")
        psql = subprocess.Popen(
            ["docker", "exec", "-i", args.pg_container, "psql", "-U", args.pg_user, "-d", args.pg_database,
             "-X", "-q", "-At", "-F", "|"], stdin=subprocess.PIPE, stdout=pg_log, stderr=pg_log, text=True)
    started_cpu = time.process_time()
    end = time.monotonic() + args.seconds
    with os.fdopen(os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        while time.monotonic() < end:
            tick = time.monotonic()
            out.write(json.dumps(sample(cgroup, args.process)) + "\n")
            if psql:
                psql.stdin.write(PG_QUERY)
                psql.stdin.flush()
            time.sleep(max(0, INTERVAL_SECONDS - (time.monotonic() - tick)))
        out.write(json.dumps({"sampler_cpu_seconds": time.process_time() - started_cpu,
                              "seconds": args.seconds}) + "\n")
    if psql:
        psql.stdin.close()
        psql.wait(timeout=20)
        pg_log.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
