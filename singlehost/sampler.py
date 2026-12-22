"""Resource sampling aligned to measured trial windows.

A background thread reads cgroup v2 files and /proc/stat once per interval; a second one queries
PostgreSQL, so a slow query cannot delay the cgroup samples. `start` and `stop` each take a
synchronous sample, which brackets every window recorded in between.

Counters (CPU, throttling, IO, WAL, checkpoints, steal) are linearly interpolated at both window
edges between the two neighbouring samples, so a difference spans exactly the measured window.
Gauges (memory, connections, replication lag) use only samples taken inside the window.
`memory_peak` is the kernel's peak since the container's cgroup was created, not a window peak.
The PostgreSQL query runs inside the database being measured; its small cost is part of the result.
"""
import bisect
import json
import os
from pathlib import Path
import re
import threading
import time

from singlehost.stats import NOT_MEASURED, is_number

SERVER_SERVICES = ("app", "postgres")
GENERATOR = "loadgen"
SATURATED_CPU_FRACTION = 0.9
MATERIAL_THROTTLE_FRACTION = 0.05
MAX_EDGE_GAP_INTERVALS = 5
WALL_CLOCK_TOLERANCE_SECONDS = 0.25
MAX_TREE_SEARCHES = 3
JOIN_TIMEOUT_SECONDS = 15
MICROSECONDS = 1_000_000
STEAL_FIELD = 8

COUNTERS = {"cpu_us": "cpu_us", "cpu_throttled_us": "cpu_throttled_us",
            "io_read_bytes": "io_read_bytes", "io_write_bytes": "io_write_bytes"}
GAUGES = {"memory_current_max": "memory_current", "memory_peak": "memory_peak",
          "anon_max": "anon", "file_max": "file"}
POSTGRES_COUNTERS = {"wal_bytes": "wal_position", "checkpoints": "checkpoints"}
POSTGRES_GAUGES = {"active_connections_max": "active_connections",
                   "replication_lag_bytes_max": "replication_lag_bytes"}

POSTGRES_SQL = (
    "SELECT json_build_object("
    "'wal_position', pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0'), "
    "'checkpoints', (SELECT num_done FROM pg_stat_checkpointer), "
    "'database_bytes', pg_database_size(current_database()), "
    "'active_connections', (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
    "AND state = 'active' AND pid <> pg_backend_pid()), "
    "'replication_lag_bytes', (SELECT max(pg_wal_lsn_diff(pg_current_wal_lsn(), "
    "coalesce(confirmed_flush_lsn, restart_lsn))) FROM pg_replication_slots))::text")


def _read_flat(path):
    """Parse a cgroup "name value" file."""
    pairs = (line.split() for line in path.read_text().splitlines())
    return {pair[0]: int(pair[1]) for pair in pairs if len(pair) == 2}


def _read_io(path):
    totals = {"rbytes": 0, "wbytes": 0}
    for line in path.read_text().splitlines():
        for item in line.split()[1:]:
            name, _, value = item.partition("=")
            if name in totals:
                totals[name] += int(value)
    return totals


def _attempt(reader, *args):
    try:
        return reader(*args)
    except (OSError, ValueError, IndexError):
        return None


def read_cgroup(path):
    """Return every available value of one container's cgroup; unavailable values are left out."""
    cpu = _attempt(_read_flat, path / "cpu.stat") or {}
    memory = _attempt(_read_flat, path / "memory.stat") or {}
    io = _attempt(_read_io, path / "io.stat") or {}
    values = {
        "cpu_us": cpu.get("usage_usec"), "cpu_throttled_us": cpu.get("throttled_usec"),
        "memory_current": _attempt(lambda: int((path / "memory.current").read_text())),
        "memory_peak": _attempt(lambda: int((path / "memory.peak").read_text())),
        "anon": memory.get("anon"), "file": memory.get("file"),
        "io_read_bytes": io.get("rbytes"), "io_write_bytes": io.get("wbytes"),
    }
    return {name: value for name, value in values.items() if value is not None}


def read_steal_us(proc_root, clock_ticks):
    first = (Path(proc_root) / "stat").read_text().splitlines()[0].split()
    if first[0] != "cpu":
        raise ValueError("unexpected /proc/stat layout")
    return int(first[STEAL_FIELD]) * MICROSECONDS // clock_ticks


class CgroupLocator:
    """Find a container's cgroup directory from its full id, for either Docker cgroup driver."""

    def __init__(self, root):
        self.root = Path(root)
        self._found = {}
        self._searches = {}

    def _search(self, container_id):
        names = {f"docker-{container_id}.scope", container_id}
        for parent, directories, _ in os.walk(self.root):
            match = names.intersection(directories)
            if match:
                return Path(parent) / match.pop()
        return None

    def locate(self, container_id):
        candidates = (self._found.get(container_id),
                      self.root / "system.slice" / f"docker-{container_id}.scope",
                      self.root / "docker" / container_id)
        for path in candidates:
            if path is not None and path.is_dir():
                return path
        searches = self._searches.get(container_id, 0)
        if searches >= MAX_TREE_SEARCHES:
            return None
        self._searches[container_id] = searches + 1
        found = self._search(container_id)
        if found is not None:
            self._found[container_id] = found
        return found


def counter_delta(points, start, end, max_gap):
    """Growth of a counter over [start, end]; returns (value, None) or (None, reason).

    `points` are (monotonic seconds, value) in time order.
    """
    times = [t for t, _ in points]
    first = bisect.bisect_right(times, start) - 1
    last = bisect.bisect_left(times, end)
    if first < 0 or last >= len(points):
        return None, "no bracketing samples"
    span = points[first:last + 1]
    if any(later[1] < earlier[1] for earlier, later in zip(span, span[1:])):
        return None, "counter reset"

    def value_at(moment, low, high):
        return low[1] + (high[1] - low[1]) * (moment - low[0]) / (high[0] - low[0])

    if span[1][0] - span[0][0] > max_gap or span[-1][0] - span[-2][0] > max_gap:
        return None, "bracketing samples too far apart"
    return value_at(end, *span[-2:]) - value_at(start, *span[:2]), None


class Sampler:
    def __init__(self, container_ids, postgres_exec, interval=1.0, proc_root="/proc",
                 cgroup_root="/sys/fs/cgroup", limits=None, clock=time.monotonic,
                 wall_clock=time.time, clock_ticks=None):
        if not container_ids or any(not re.fullmatch(r"[a-f0-9]{64}", str(i)) for i in container_ids.values()):
            raise ValueError("full container ids required")
        if not is_number(interval) or interval <= 0:
            raise ValueError("sampling interval must be positive")
        self.container_ids = dict(container_ids)
        self.interval = interval
        self.limits = dict(limits or {})
        self._postgres_exec = postgres_exec
        self._proc_root = proc_root
        self._cgroup_root = cgroup_root
        self._locator = CgroupLocator(cgroup_root)
        self._clock, self._wall_clock = clock, wall_clock
        self._ticks = clock_ticks or os.sysconf("SC_CLK_TCK")
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._threads = ()
        self._samples, self._postgres_samples = [], []
        self._recorded, self._last_end = set(), 0

    # --- collection ---------------------------------------------------------------------------

    def _sample_host(self):
        services = {}
        for service, container_id in self.container_ids.items():
            path = self._locator.locate(container_id)
            services[service] = read_cgroup(path) if path else {}
        sample = {"mono": self._clock(), "wall": self._wall_clock(), "services": services,
                  "steal_us": _attempt(read_steal_us, self._proc_root, self._ticks)}
        with self._lock:
            self._samples.append(sample)

    def _sample_postgres(self):
        before = self._clock()
        try:
            values = json.loads(self._postgres_exec(POSTGRES_SQL))
        except Exception:  # the callable is the caller's; any failure means "not measured"
            return
        if not isinstance(values, dict):
            return
        moment = (before + self._clock()) / 2
        with self._lock:
            self._postgres_samples.append(
                {"mono": moment, **{k: v for k, v in values.items() if is_number(v)}})

    def sample(self):
        """Take one synchronous sample of everything."""
        self._sample_host()
        self._sample_postgres()

    def _loop(self, take):
        while not self._done.wait(self.interval):
            take()

    def start(self):
        if self._threads:
            raise RuntimeError("sampler is already running")
        with self._lock:
            self._samples, self._postgres_samples = [], []
        self._locator = CgroupLocator(self._cgroup_root)
        self._done = threading.Event()
        self.sample()
        self._threads = tuple(threading.Thread(target=self._loop, args=(take,), daemon=True)
                              for take in (self._sample_host, self._sample_postgres))
        for thread in self._threads:
            thread.start()

    def stop(self):
        if not self._threads:
            return
        self._done.set()
        for thread in self._threads:
            thread.join(timeout=JOIN_TIMEOUT_SECONDS)
        self._threads = ()
        self.sample()

    # --- evaluation ---------------------------------------------------------------------------

    def _snapshot(self):
        with self._lock:
            return (sorted(self._samples, key=lambda s: s["mono"]),
                    sorted(self._postgres_samples, key=lambda s: s["mono"]))

    def _window(self, samples, start_ms, end_ms, notes):
        """Convert the wall-clock window to monotonic seconds, refusing clock steps."""
        if not samples:
            notes.append("no samples")
            return None
        margin = self.interval * MAX_EDGE_GAP_INTERVALS
        near = [s["wall"] - s["mono"] for s in samples
                if start_ms / 1000 - margin <= s["wall"] <= end_ms / 1000 + margin]
        if not near:
            notes.append("no samples near the window")
            return None
        if max(near) - min(near) > WALL_CLOCK_TOLERANCE_SECONDS:
            notes.append("wall clock discontinuity")
            return None
        return start_ms / 1000 - near[0], end_ms / 1000 - near[0]

    def _delta(self, rows, key, window, label, notes):
        points = [(row["mono"], row[key]) for row in rows if row.get(key) is not None]
        if not points:
            notes.append(f"{label}: unavailable")
            return NOT_MEASURED
        value, reason = counter_delta(points, *window, self.interval * MAX_EDGE_GAP_INTERVALS)
        if reason:
            notes.append(f"{label}: {reason}")
            return NOT_MEASURED
        return round(value)

    @staticmethod
    def _maximum(rows, key, window):
        inside = [r[key] for r in rows if window[0] <= r["mono"] <= window[1] and r.get(key) is not None]
        return round(max(inside)) if inside else NOT_MEASURED

    def _service(self, samples, service, window, notes):
        rows = [{"mono": s["mono"], **s["services"][service]} for s in samples]
        return {**{name: self._delta(rows, key, window, f"{service}.{name}", notes)
                   for name, key in COUNTERS.items()},
                **{name: self._maximum(rows, key, window) for name, key in GAUGES.items()}}

    def _postgres(self, rows, window, notes):
        result = {name: self._delta(rows, key, window, f"postgres.{name}", notes)
                  for name, key in POSTGRES_COUNTERS.items()}
        inside = [r["database_bytes"] for r in rows
                  if window[0] <= r["mono"] <= window[1] and "database_bytes" in r]
        return {**result, "database_bytes": inside[-1] if inside else NOT_MEASURED,
                **{name: self._maximum(rows, key, window) for name, key in POSTGRES_GAUGES.items()}}

    def _saturated(self, generator, window):
        seconds = window[1] - window[0]
        throttled, used = generator["cpu_throttled_us"], generator["cpu_us"]
        if is_number(throttled) and throttled >= MATERIAL_THROTTLE_FRACTION * seconds * MICROSECONDS:
            return True
        limit = self.limits.get(GENERATOR)
        if not is_number(limit) or limit <= 0 or not is_number(used):
            return NOT_MEASURED
        return used >= SATURATED_CPU_FRACTION * limit * seconds * MICROSECONDS

    def _claim(self, trial_id, start_ms, end_ms, valid_ops):
        for value in (start_ms, end_ms, valid_ops):
            if type(value) is not int or value < 0:
                raise ValueError("window and valid_ops must be non-negative integers")
        if end_ms <= start_ms:
            raise ValueError("empty measured window")
        if trial_id in self._recorded or start_ms < self._last_end:
            raise ValueError("trial or window was already recorded")
        self._recorded = self._recorded | {trial_id}
        self._last_end = end_ms

    def record(self, trial_id, start_unix_ms, end_unix_ms, valid_ops):
        """Return the resources.jsonl row of one trial. Server cost covers app and postgres only."""
        self._claim(trial_id, start_unix_ms, end_unix_ms, valid_ops)
        samples, _ = self._snapshot()
        if self._threads and samples[-1]["wall"] * 1000 < end_unix_ms:
            self.sample()
        elif self._threads:
            self._sample_postgres()
        samples, postgres_rows = self._snapshot()
        notes = []
        window = self._window(samples, start_unix_ms, end_unix_ms, notes)
        if window is None:
            samples, postgres_rows, window = [], [], (0.0, 0.0)
        services = {service: self._service(samples, service, window, notes) for service in self.container_ids}
        server = [services.get(name, {}).get("cpu_us") for name in SERVER_SERVICES]
        measured = valid_ops > 0 and all(is_number(value) for value in server)
        generator = services.get(GENERATOR)
        return {
            "trial_id": trial_id,
            "window": {"start_unix_ms": start_unix_ms, "end_unix_ms": end_unix_ms},
            "services": services,
            "postgres": self._postgres(postgres_rows, window, notes),
            "host": {"steal_us": self._delta(samples, "steal_us", window, "host.steal_us", notes)},
            "cpu_us_per_valid_op": round(sum(server) / valid_ops, 3) if measured else NOT_MEASURED,
            "generator_saturated": self._saturated(generator, window) if generator and samples else NOT_MEASURED,
            "samples": sum(window[0] <= s["mono"] <= window[1] for s in samples),
            "notes": notes,
        }
