#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN resource samplers: thread lifecycle, SUT probe parsing, CPU deltas.

The Sampler takes an injected `sample` callable, so lifecycle and coverage rules
are testable without hosts. SUT probes are read over SSH in a tagged line format:
  T <unix_ms>            timestamp
  S cpu <ticks...>       first line of /proc/stat
  M <key> <kB>           selected /proc/meminfo values
  K <name> <cpu%> <usage>  one docker stats row per container
"""

import threading
import time

PROBE_MEM_KEYS = ("MemAvailable", "SwapTotal", "SwapFree")
_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "kB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def parse_mem_usage(text):
    """Return used bytes from docker stats 'used / limit' text, e.g. '800MiB / 4GiB'."""
    used = text.split("/", 1)[0].strip()
    for suffix in sorted(_UNITS, key=len, reverse=True):
        if used.endswith(suffix):
            return int(float(used[: -len(suffix)]) * _UNITS[suffix])
    raise ValueError("unrecognised memory usage unit")


PROCESS_KEYS = frozenset({"ticks", "rss_bytes", "swap_bytes"})


def parse_sut_probe(text):
    """Parse one tagged probe; a probe without T, S and at least one container or process row is refused."""
    sample = {"t_unix_ms": None, "cpu_ticks": None, "containers": {}, "meminfo_kb": {}}
    process = {}
    for line in text.splitlines():
        tag, _, rest = line.partition(" ")
        if tag == "T":
            sample["t_unix_ms"] = int(rest)
        elif tag == "S":
            fields = rest.split()
            _require(fields[0] == "cpu", "unexpected /proc/stat line")
            sample["cpu_ticks"] = [int(v) for v in fields[1:]]
        elif tag == "M":
            key, value = rest.split()
            if key in PROBE_MEM_KEYS:
                sample["meminfo_kb"][key] = int(value)
        elif tag == "C":
            fields = rest.split()
            _require(len(fields) == 4, "malformed container counter row")
            name, usage_usec, memory_bytes, stamp_ms = fields
            sample["containers"][name] = {
                "usage_usec": int(usage_usec), "mem_bytes": int(memory_bytes), "t_unix_ms": int(stamp_ms)}
        elif tag == "P":
            process["ticks"] = int(rest)
        elif tag == "N":
            rss_kb, swap_kb = rest.split()
            process["rss_bytes"] = int(rss_kb) * 1024
            process["swap_bytes"] = int(swap_kb) * 1024
    _require(sample["t_unix_ms"] is not None and sample["cpu_ticks"] is not None, "probe missing T or S line")
    _require(process == {} or set(process) == PROCESS_KEYS, "probe has a partial native process row")
    sample["process"] = process or None
    _require(sample["containers"] or sample["process"], "probe has no container or process rows")
    _require(all(key in sample["meminfo_kb"] for key in PROBE_MEM_KEYS), "probe missing meminfo values")
    sample["swap_total_bytes"] = sample["meminfo_kb"]["SwapTotal"] * 1024
    sample["swap_free_bytes"] = sample["meminfo_kb"]["SwapFree"] * 1024
    return sample


def cpu_busy_pct(before, after):
    """Busy percentage between two /proc/stat cpu tick vectors (idle includes iowait)."""
    deltas = [b - a for a, b in zip(before, after)]
    total = sum(deltas)
    _require(total > 0, "CPU counters did not advance")
    idle = deltas[3] + (deltas[4] if len(deltas) > 4 else 0)
    return 100.0 * (total - idle) / total


MIN_JOIN_SECONDS = 5.0
JOIN_INTERVALS = 3


class Sampler:
    """Collect samples from `sample()` every `interval` seconds on a daemon thread."""

    def __init__(self, sample, interval=1.0, join_timeout=None):
        self._sample = sample
        self._interval = interval
        self._join_timeout = max(MIN_JOIN_SECONDS, interval * JOIN_INTERVALS) if join_timeout is None else join_timeout
        self._rows = []
        self._error = None
        self._stop = threading.Event()
        self._thread = None
        self.thread_name = f"sampler-{id(self)}"

    def start(self):
        self._thread = threading.Thread(target=self._run, name=self.thread_name, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                self._rows.append(self._sample())
            except Exception as exc:  # any fault is recorded and fails the window; a truncated window is never valid
                self._error = f"{type(exc).__name__}: {exc}"
                return
            self._stop.wait(self._interval)

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._join_timeout)
            if self._thread.is_alive() and self._error is None:
                # A probe still in flight at stop has an unknown window; it must not count as coverage.
                self._error = f"still running {self._join_timeout:g} s after stop"
        return list(self._rows)

    def require_window(self, *, minimum):
        _require(self._error is None, f"sampler failed: {self._error}")
        _require(len(self._rows) >= minimum, f"insufficient sample coverage: {len(self._rows)} < {minimum}")
        return list(self._rows)
