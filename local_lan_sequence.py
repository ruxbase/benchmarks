#!/usr/bin/env python3
"""Sequential LOCAL_BARE_METAL_LAN platform lifecycle with classified failures.

For each platform in order: stop every other platform, verify the shared slice, start this
platform, verify its identity, placement, fixture and containment, run its planned slots,
verify post-run integrity, then stop it without deleting data.

Failures are classified:
  SharedFailure    infrastructure-wide (the slice, exposure of a forbidden port, a platform that
                   cannot be stopped). It stops the campaign; later platforms are marked
                   NOT_RUN_CAMPAIGN_STOPPED.
  PlatformFailure  confined to one platform (start, identity, placement, fixture, containment,
                   integrity). It is recorded, and the next platform still runs.

Trial evidence already written is never replaced by a later stop or integrity failure.
The lifecycle's `stop` must be idempotent: stopping a stopped platform is a no-op.
"""

import local_lan_campaign as camp

NOT_RUN_PLATFORM = "NOT_RUN_PLATFORM_FAILED"
NOT_RUN_STOPPED = "NOT_RUN_CAMPAIGN_STOPPED"
STATE_COMPLETED = "COMPLETED"
STATE_PLATFORM = "PLATFORM_FAILED"
STATE_INTEGRITY = "INTEGRITY_FAILED"
STATE_SHARED = "SHARED_FAILURE"
STATE_NOT_RUN = "NOT_RUN"


class SharedFailure(RuntimeError):
    """Infrastructure-wide: stops the campaign."""


class PlatformFailure(RuntimeError):
    """Confined to one platform: recorded, and the campaign continues."""

    def __init__(self, phase, reason):
        super().__init__(reason)
        self.phase = phase


def _cells(platform):
    return [cell for cell in camp.MATRIX if cell["platform"] == platform]


def _marked(platform, status):
    """This platform's matrix cells; planned slots get `status`, other statuses are kept."""
    return [dict(cell, status=status) if cell["status"] == "PLANNED" else dict(cell) for cell in _cells(platform)]


def _stage(phase, call, *args):
    try:
        call(*args)
    except SharedFailure:
        raise
    except Exception as exc:
        raise PlatformFailure(phase, str(exc)) from exc


def _shared_stage(call, *args):
    try:
        call(*args)
    except SharedFailure:
        raise
    except Exception as exc:
        raise SharedFailure(f"shared envelope: {exc}") from exc


def _stop(lifecycle, platform):
    try:
        lifecycle.stop(platform)
    except Exception as exc:
        raise SharedFailure(f"could not stop {platform}: {exc}") from exc


def _containment(lifecycle, platform):
    problems = lifecycle.contained(platform)
    if problems["shared"]:
        raise SharedFailure("; ".join(problems["shared"]))
    if problems["platform"]:
        raise PlatformFailure("containment", "; ".join(problems["platform"]))


def _prepare(platform, lifecycle):
    """Prove the shared slice, then this platform's identity, placement, fixture and containment."""
    _shared_stage(lifecycle.verify_slice)
    _stage("start", lifecycle.start, platform)
    _stage("identity", lifecycle.verify_identity, platform)
    _stage("placement", lifecycle.verify_placement, platform)
    _stage("fixture", lifecycle.verify_fixture, platform)
    _containment(lifecycle, platform)


def _run_platform(platform, lifecycle, runner, record):
    """Run one platform's slots and store its (rows, outcome). Raises SharedFailure to stop the campaign."""
    others = [other for other in camp.PLATFORM_ORDER if other != platform]
    for other in others:
        _stop(lifecycle, other)
    try:
        try:
            _prepare(platform, lifecycle)
        except PlatformFailure as exc:
            record[platform] = (_marked(platform, NOT_RUN_PLATFORM),
                                {"state": STATE_PLATFORM, "phase": exc.phase, "reason": str(exc)})
            return
        try:
            rows = [row for row in camp.execute(runner, blocked_platforms=others) if row["platform"] == platform]
        except SharedFailure:
            raise
        except Exception as exc:  # an unexpected trial error is recorded for this platform, never a crash
            record[platform] = (_marked(platform, NOT_RUN_PLATFORM),
                                {"state": STATE_PLATFORM, "phase": "trial", "reason": str(exc)})
            return
        record[platform] = (rows, {"state": STATE_COMPLETED})
        try:
            _stage("integrity", lifecycle.verify_integrity, platform)
        except PlatformFailure as exc:
            record[platform] = (rows, {"state": STATE_INTEGRITY, "phase": exc.phase, "reason": str(exc)})
    finally:
        _stop(lifecycle, platform)


def run_sequence(lifecycle, runner):
    """Run every platform one at a time. Returns (rows in matrix order, outcome per platform)."""
    record = {}
    stopped_by = None
    for platform in camp.PLATFORM_ORDER:
        if stopped_by is not None:
            record[platform] = (_marked(platform, NOT_RUN_STOPPED), {"state": STATE_NOT_RUN, "reason": stopped_by})
            continue
        try:
            _run_platform(platform, lifecycle, runner, record)
        except SharedFailure as exc:
            stopped_by = str(exc)
            kept_rows = record.get(platform, (_marked(platform, NOT_RUN_STOPPED), None))[0]
            record[platform] = (kept_rows, {"state": STATE_SHARED, "reason": stopped_by})
    return _assemble(record), {platform: record[platform][1] for platform in camp.PLATFORM_ORDER}


def _assemble(record):
    """Rows in the campaign matrix order, each taken from its own platform's result."""
    queues = {platform: iter(record[platform][0]) for platform in camp.PLATFORM_ORDER}
    return [next(queues[cell["platform"]]) for cell in camp.MATRIX]


def campaign_exit_code(outcomes, rows):
    """Zero only when every platform completed and the rows carry no failing status."""
    if any(outcome["state"] != STATE_COMPLETED for outcome in outcomes.values()):
        return 1
    return camp.exit_code_for(rows)
