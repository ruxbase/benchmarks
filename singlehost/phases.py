"""Accumulate wall time per named phase into a run's timings."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import time
from typing import Callable, ContextManager, Iterator

Timed = Callable[[str], ContextManager[None]]


def untimed(name: str) -> ContextManager[None]:
    return nullcontext()


def timer(timings: dict) -> Timed:
    """`with timed("warmup"):` adds the block's duration to timings["warmup_seconds"],
    also when the block raises."""
    @contextmanager
    def timed(name: str) -> Iterator[None]:
        key, started = f"{name}_seconds", time.monotonic()
        try:
            yield
        finally:
            timings[key] = timings.get(key, 0.0) + time.monotonic() - started
    return timed
