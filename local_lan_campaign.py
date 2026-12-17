#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN bounded campaign matrix, duration accounting and fail-closed loop.

The matrix is the owner-approved subset. Only PLANNED cells are executed. Every
other cell keeps its recorded disposition (NOT_RUN or NOT_EQUIVALENT) and is
never counted as a success. A failed trial blocks the rest of that platform only;
other platforms still run in the approved order, one stack at a time.
"""

PLATFORM_ORDER = ("ruxbase", "supabase", "appwrite", "trailbase")
HARD_MAX_SECONDS = 1800
MEASURED_SECONDS = 10
WARM_UP_SECONDS = 10
MIXED_RATE = 10
SCENARIO_RATE = 100
DIAGNOSTIC_STATUS = "DIAGNOSTIC_PASS"

# Modes that are planned for each platform. Storage (B08) and timed CRUD (B01)
# stay NOT_RUN everywhere; Appwrite mixed (B02) and realtime (B05) are NOT_EQUIVALENT.
_CORE_MODES = ("read", "query", "auth")
_PLANNED = {
    "ruxbase": _CORE_MODES + ("mixed", "realtime"),
    "supabase": _CORE_MODES + ("mixed", "realtime"),
    "appwrite": _CORE_MODES,
    "trailbase": _CORE_MODES + ("mixed", "realtime"),
}
_NON_EQUIVALENT = {("appwrite", "mixed"): "B02 mixed not equivalent", ("appwrite", "realtime"): "B05 realtime not equivalent"}
_NOT_RUN_MODES = ("storage", "timed_crud")


def _rate_for(mode):
    return MIXED_RATE if mode == "mixed" else SCENARIO_RATE


HARNESS_PENDING = "NOT_RUN_HARNESS_PENDING"
NON_BLOCKING_STATUSES = frozenset({HARNESS_PENDING})
EXCLUDED_STATUSES = frozenset({"NOT_RUN", "NOT_EQUIVALENT"})
_MODE_ORDER = ("read", "query", "mixed", "auth", "realtime")


def _build_matrix():
    rows = []
    for platform in PLATFORM_ORDER:
        for mode in _MODE_ORDER + _NOT_RUN_MODES:
            key = (platform, mode)
            if mode in _NOT_RUN_MODES:
                rows.append(_row(platform, mode, "NOT_RUN"))
            elif key in _NON_EQUIVALENT:
                rows.append(_row(platform, mode, "NOT_EQUIVALENT", note=_NON_EQUIVALENT[key]))
            elif mode in _PLANNED[platform]:
                rows.append(_row(platform, mode, "PLANNED", rate=_rate_for(mode)))
            else:
                rows.append(_row(platform, mode, "NOT_RUN"))
    return tuple(rows)


def _row(platform, mode, status, rate=None, note=None):
    return {
        "platform": platform,
        "mode": mode,
        "status": status,
        "rate": rate,
        "seconds": MEASURED_SECONDS if status == "PLANNED" else None,
        "warm_up_seconds": WARM_UP_SECONDS if status == "PLANNED" else None,
        "note": note,
    }


MATRIX = _build_matrix()


def scheduled_seconds(platform=None):
    """Measured plus warm-up seconds for planned slots, optionally for one platform."""
    total = 0
    for row in MATRIX:
        if row["status"] != "PLANNED":
            continue
        if platform is not None and row["platform"] != platform:
            continue
        total += row["seconds"] + row["warm_up_seconds"]
    return total


def execute(runner, blocked_platforms=()):
    """Run each planned slot in matrix order and return one row per matrix cell.

    `runner(row)` returns a status string. Any status other than DIAGNOSTIC_PASS
    stops the remaining planned slots of that platform, marked BLOCKED_AFTER_FAILURE.
    Platforms listed in `blocked_platforms` are marked BLOCKED and not run.
    """
    failed = set()
    results = []
    for cell in MATRIX:
        row = dict(cell)
        if row["status"] == "PLANNED":
            row["status"] = _planned_status(row, runner, blocked_platforms, failed)
        results.append(row)
    return results


def _planned_status(row, runner, blocked_platforms, failed):
    platform = row["platform"]
    if platform in blocked_platforms:
        return "BLOCKED"
    if platform in failed:
        return "BLOCKED_AFTER_FAILURE"
    status = runner(row)
    if status != DIAGNOSTIC_STATUS and status not in NON_BLOCKING_STATUSES:
        failed.add(platform)
    return status


def exit_code_for(rows):
    """0 only when every planned outcome passed. Excluded cells never count as passes or failures."""
    planned = [row["status"] for row in rows if row["status"] not in EXCLUDED_STATUSES]
    if not planned:
        raise ValueError("no planned outcomes to judge; refusing to report success")
    return 0 if all(status == DIAGNOSTIC_STATUS for status in planned) else 1
