"""Resource sampling around one measured trial.

The caller warms the server up first, then calls `start`, runs the trial, calls `stop` and finally
`record`. `start` and `stop` each take a synchronous sample; these two samples bracket the trial.
In between, a background thread reads cgroup v2 files and /proc/stat once per interval and a second
one queries PostgreSQL, so a slow query cannot delay the cgroup samples.

Counters (CPU, throttling, IO, WAL, checkpoints, steal) are the difference between the two
bracketing samples and are never interpolated. They therefore also contain everything that happens
between a bracketing sample and the generator's own timed window: idle time, the generator's
start-up requests and realtime subscriptions, and its read-back of sampled writes. The row records both the generator window
and the longer sampled interval. Gauges (memory, connections, replication lag) use every sample of
the interval. `memory_peak` is the kernel's peak since the container's cgroup was created.

The PostgreSQL query runs inside the database being measured. The two bracketing queries fall
outside the CPU interval; the cost of the ones in between is charged to PostgreSQL.
"""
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


def counter_delta(values):
    """Growth from the first to the last value; returns (value, None) or (None, reason).

    The first and last values are the bracketing samples; None marks a value that was not read.
    """
    known = [value for value in values if value is not None]
    if not known:
        return None, "unavailable"
    if values[0] is None or values[-1] is None:
        return None, "no bracketing sample"
    if any(later < earlier for earlier, later in zip(known, known[1:])):
        return None, "counter reset"
    return values[-1] - values[0], None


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
        self._interval = None  # (host samples, PostgreSQL samples), both starting and ending with a bracket
        self._recorded = frozenset()

    # --- collection ---------------------------------------------------------------------------

    def _read_host(self):
        services = {}
        for service, container_id in self.container_ids.items():
            path = self._locator.locate(container_id)
            services[service] = read_cgroup(path) if path else {}
        return {"mono": self._clock(), "wall": self._wall_clock(), "services": services,
                "steal_us": _attempt(read_steal_us, self._proc_root, self._ticks)}

    def _read_postgres(self):
        """Every available value; empty when the query failed."""
        try:
            values = json.loads(self._postgres_exec(POSTGRES_SQL))
        except Exception:  # the callable is the caller's; any failure means "not measured"
            return {}
        return {k: v for k, v in values.items() if is_number(v)} if isinstance(values, dict) else {}

    def _append(self, samples, read):
        sample = read()
        with self._lock:
            samples.append(sample)

    def sample(self):
        """Take one sample of everything between the brackets."""
        self._append(self._samples, self._read_host)
        self._append(self._postgres_samples, self._read_postgres)

    def _loop(self, done, samples, read):
        while not done.wait(self.interval):
            self._append(samples, read)

    def start(self):
        """Take the opening sample, then sample in the background until `stop`."""
        if self._threads:
            raise RuntimeError("sampler is already running")
        self._interval = None
        self._locator = CgroupLocator(self._cgroup_root)
        self._done = threading.Event()
        # PostgreSQL first, so that the cost of this query is not part of the CPU interval.
        self._postgres_samples = [self._read_postgres()]
        self._samples = [self._read_host()]
        self._threads = tuple(
            threading.Thread(target=self._loop, args=(self._done, samples, read), daemon=True)
            for samples, read in ((self._samples, self._read_host), (self._postgres_samples, self._read_postgres)))
        for thread in self._threads:
            thread.start()

    def stop(self):
        """Take the closing sample at once, then end the background sampling."""
        if not self._threads:
            return
        self._done.set()
        with self._lock:  # Whatever a thread still appends after this belongs to no trial.
            samples, postgres_samples = list(self._samples), list(self._postgres_samples)
        samples = [*samples, self._read_host()]
        for thread in self._threads:
            thread.join(timeout=JOIN_TIMEOUT_SECONDS)
        self._threads = ()
        self._interval = samples, [*postgres_samples, self._read_postgres()]

    # --- evaluation ---------------------------------------------------------------------------

    @staticmethod
    def _problem(samples, start_ms, end_ms):
        """Why the bracketing samples cannot describe this window, or None."""
        offsets = [sample["wall"] - sample["mono"] for sample in samples]
        if max(offsets) - min(offsets) > WALL_CLOCK_TOLERANCE_SECONDS:
            return "wall clock discontinuity"
        opened, closed = samples[0]["wall"], samples[-1]["wall"]
        if (start_ms / 1000 < opened - WALL_CLOCK_TOLERANCE_SECONDS
                or end_ms / 1000 > closed + WALL_CLOCK_TOLERANCE_SECONDS):
            return "window is not inside the sampled interval"
        return None

    @staticmethod
    def _delta(rows, key, label, notes):
        value, reason = counter_delta([row.get(key) for row in rows])
        if reason:
            notes.append(f"{label}: {reason}")
            return NOT_MEASURED
        return round(value)

    @staticmethod
    def _maximum(rows, key):
        values = [row[key] for row in rows if row.get(key) is not None]
        return round(max(values)) if values else NOT_MEASURED

    def _service(self, samples, service, notes):
        rows = [sample["services"][service] for sample in samples]
        return {**{name: self._delta(rows, key, f"{service}.{name}", notes) for name, key in COUNTERS.items()},
                **{name: self._maximum(rows, key) for name, key in GAUGES.items()}}

    def _postgres(self, rows, notes):
        sizes = [row["database_bytes"] for row in rows if "database_bytes" in row]
        return {**{name: self._delta(rows, key, f"postgres.{name}", notes)
                   for name, key in POSTGRES_COUNTERS.items()},
                "database_bytes": sizes[-1] if sizes else NOT_MEASURED,
                **{name: self._maximum(rows, key) for name, key in POSTGRES_GAUGES.items()}}

    def _saturated(self, generator, seconds):
        """Judge the generator's whole CPU use against its timed window only. Work outside the window
        can make this report saturation too early, never too late."""
        throttled, used = generator["cpu_throttled_us"], generator["cpu_us"]
        if is_number(throttled) and throttled >= MATERIAL_THROTTLE_FRACTION * seconds * MICROSECONDS:
            return True
        limit = self.limits.get(GENERATOR)
        if not is_number(limit) or limit <= 0 or not is_number(used):
            return NOT_MEASURED
        return used >= SATURATED_CPU_FRACTION * limit * seconds * MICROSECONDS

    def _claim(self, trial_id, start_ms, end_ms, valid_ops):
        """Hand out the finished interval once, to one trial."""
        if self._interval is None:
            raise RuntimeError("record needs a started and stopped sampling interval of its own")
        for value in (start_ms, end_ms, valid_ops):
            if type(value) is not int or value < 0:
                raise ValueError("window and valid_ops must be non-negative integers")
        if end_ms <= start_ms:
            raise ValueError("empty measured window")
        if trial_id in self._recorded:
            raise ValueError("trial was already recorded")
        interval, self._interval = self._interval, None
        self._recorded = self._recorded | {trial_id}
        return interval

    def record(self, trial_id, start_unix_ms, end_unix_ms, valid_ops):
        """Return the resources.jsonl row of the trial between the last `start` and `stop`.

        `start_unix_ms` and `end_unix_ms` are the generator's timed window. Server cost covers app
        and postgres only.
        """
        samples, postgres_rows = self._claim(trial_id, start_unix_ms, end_unix_ms, valid_ops)
        interval = {"start_unix_ms": round(samples[0]["wall"] * 1000), "end_unix_ms": round(samples[-1]["wall"] * 1000)}
        problem = self._problem(samples, start_unix_ms, end_unix_ms)
        notes = [problem] if problem else []
        if problem:
            samples, postgres_rows = [], []
        services = {service: self._service(samples, service, notes) for service in self.container_ids}
        server = [services.get(name, {}).get("cpu_us") for name in SERVER_SERVICES]
        measured = valid_ops > 0 and all(is_number(value) for value in server)
        generator, seconds = services.get(GENERATOR), (end_unix_ms - start_unix_ms) / 1000
        return {
            "trial_id": trial_id,
            "window": {"start_unix_ms": start_unix_ms, "end_unix_ms": end_unix_ms},
            "interval": interval,
            "services": services,
            "postgres": self._postgres(postgres_rows, notes),
            "host": {"steal_us": self._delta(samples, "steal_us", "host.steal_us", notes)},
            "cpu_us_per_valid_op": round(sum(server) / valid_ops, 3) if measured else NOT_MEASURED,
            "generator_saturated": self._saturated(generator, seconds) if generator else NOT_MEASURED,
            "samples": len(samples),
            "notes": notes,
        }
