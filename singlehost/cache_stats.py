"""Cache hit rate and the seeding time that cached data avoided.

A dataset records what producing it cost. A later hit avoided that much work; restoring is paid
with or without the cache and is not counted. A dataset without a record has an unknown cost,
which is counted apart and never taken as zero or estimated.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from singlehost import progress
from singlehost.proc import write_private_json

LEDGER = "cache-stats.json"
COUNTS = ("lookups", "hits", "time_saved_seconds", "hits_of_unknown_cost")


def saved(manifest: dict, *, prepared: bool) -> float | None:
    """Seconds a hit on this snapshot avoided: its seed, and its preparation when reused too."""
    cost = manifest.get("cost_seconds") or {}
    parts = [cost.get("seed"), *([cost.get("prepare")] if prepared else [])]
    return None if any(part is None for part in parts) else round(sum(parts), 1)


def _with_rate(counts: dict[str, Any]) -> dict[str, Any]:
    rate = round(counts["hits"] / counts["lookups"], 3) if counts["lookups"] else None
    return {**counts, "hit_rate": rate}


def summarize(records: list[dict]) -> dict[str, Any]:
    """One run's lookups, one per engine revision."""
    hits = [r for r in records if r["cache"] == "hit"]
    known = [r["time_saved_seconds"] for r in hits if r["time_saved_seconds"] is not None]
    return _with_rate({"lookups": len(records), "hits": len(hits),
                       "time_saved_seconds": round(float(sum(known)), 1),
                       "hits_of_unknown_cost": len(hits) - len(known)})


def _stored(home: Path) -> dict[str, Any]:
    stored = json.loads((home / LEDGER).read_text())
    counts = {key: stored[key] for key in COUNTS}
    if not all(type(value) in (int, float) and value >= 0 for value in counts.values()):
        raise ValueError("not a count")
    return counts


def totals(home: Path) -> dict[str, Any]:
    """Every run recorded in this cache directory."""
    try:
        counts = _stored(home)
    except FileNotFoundError:
        counts = dict.fromkeys(COUNTS, 0)
    except (OSError, ValueError, KeyError, TypeError):
        progress.note("warning: the cache statistics file is damaged or unreadable; counting from zero")
        counts = dict.fromkeys(COUNTS, 0)
    return _with_rate(counts)


def record(home: Path, summary: dict) -> None:
    """Called while the host lock is held, so runs do not overwrite each other. Statistics are
    auxiliary: failing to write them never fails a run."""
    before = totals(home)
    try:
        write_private_json(home / LEDGER,
                           {key: round(before[key] + summary[key], 1) for key in COUNTS})
    except OSError as exc:
        progress.note(f"warning: the cache statistics were not updated: {type(exc).__name__}")


def describe(summary: dict) -> str:
    """One line for the progress output."""
    unknown = summary["hits_of_unknown_cost"]
    if unknown and unknown == summary["hits"]:
        avoided = "the time avoided is unknown"
    else:
        avoided = (f"about {summary['time_saved_seconds']:.0f} s of seeding and preparation avoided"
                   + (f", plus {unknown} hits of unknown cost" if unknown else ""))
    return f"cache: {summary['hits']}/{summary['lookups']} hits, {avoided}"
