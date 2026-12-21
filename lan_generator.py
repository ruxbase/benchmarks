"""macOS generator CPU, from cumulative process CPU time.

`ps -o %cpu` on macOS is a decaying average over up to a minute, so it lags and damps spikes.
Instantaneous utilization is the CPU-time delta over the wall-clock delta between two samples
of cumulative `ps -o time=`. 100 % means one logical CPU fully busy.
"""
import re

_TIME = re.compile(r"^(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+(?:\.\d+)?)$")


def cpu_seconds(text):
    """Parse ps cumulative CPU time: [H:]MM:SS[.ss]."""
    match = _TIME.match(text.strip())
    if not match:
        raise ValueError("unrecognised ps time format")
    days, hours, minutes, seconds = match.groups()
    return int(days or 0) * 86400 + int(hours or 0) * 3600 + int(minutes) * 60 + float(seconds)


def instant_utilization(prev_cpu_s, prev_wall_s, cur_cpu_s, cur_wall_s):
    """Percent of one logical CPU over the interval between two samples."""
    elapsed = cur_wall_s - prev_wall_s
    if elapsed <= 0:
        raise ValueError("wall clock did not advance between samples")
    return (cur_cpu_s - prev_cpu_s) / elapsed * 100.0
