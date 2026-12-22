"""Human-readable seeding progress on stderr."""
from __future__ import annotations

import sys
import time
from typing import Callable, TextIO

INTERVAL_SECONDS = 5.0


def note(message: str) -> None:
    """A one-off status line, kept off stdout so that machine-readable output stays clean."""
    print(message, file=sys.stderr, flush=True)


def printer(stream: TextIO | None = None,
            clock: Callable[[], float] = time.monotonic) -> Callable[[str, int, int], None]:
    """One line per stage at most every few seconds, and always the final one."""
    started: dict[str, float] = {}
    shown: dict[str, float] = {}
    last: dict[str, int] = {}

    def report(stage: str, done: int, total: int) -> None:
        now = clock()
        begin = started.setdefault(stage, now)
        if last.get(stage) == done or done < total and now - shown.get(stage, float("-inf")) < INTERVAL_SECONDS:
            return
        shown[stage], last[stage] = now, done
        elapsed = now - begin
        rate = done / elapsed if elapsed >= 1 and done else 0.0
        eta = f", about {(total - done) / rate:.0f} s left" if rate and done < total else ""
        speed = f", {rate:.0f}/s" if rate else ""
        print(f"{stage}: {done}/{total} records, {elapsed:.0f} s{speed}{eta}",
              file=stream or sys.stderr, flush=True)
    return report
