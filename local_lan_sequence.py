#!/usr/bin/env python3
"""Sequential LOCAL_BARE_METAL_LAN platform lifecycle with classified failures.

For each platform in order: stop every other platform, verify the shared slice, start this
platform, verify its identity, placement, fixture and containment, run its planned slots,
verify post-run integrity, then stop it without deleting data. A platform is COMPLETED only once its
post-run integrity check passes; until then it is CHECK_PENDING.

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
STATE_CHECK_PENDING = "CHECK_PENDING"  # trials finished; the post-workload check has not yet recorded a result
STATE_NOT_RUN = "NOT_RUN"
STATE_BLOCKED = "BLOCKED_READINESS"
INTEGRITY_PASS = "PASS"
# Platforms whose planned LAN cells are recorded BLOCKED: never started, verified or trialed. A stop is still
# issued as a safety step (see _run_platform).
BLOCKED_PLATFORMS = {
    "appwrite": "LAN readiness gate failed (tunnel rehearsals, 100 req/s, 10 s): read 856 valid / 144 dropped / "
                "0 invalid, P95 1571 ms (rehearsal-appwrite-read-100-20261217T115853Z); query 809 valid / "
                "191 dropped / 0 invalid, P95 2264 ms (rehearsal-appwrite-query-100-20261217T115906Z). An earlier "
                "read attempt (rehearsal-appwrite-read-100-20261217T113448Z) had 447 valid, 204 dropped, 349 invalid. "
                "The API's 0.5 CPU quota is a documented confounder, not a measured Appwrite limit; the gate stays "
                "closed and nothing was measured.",
}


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
    _stage("ready", lifecycle.wait_ready, platform)
    _stage("bindings", lifecycle.verify_bindings, platform)
    _stage("fixture", lifecycle.verify_fixture, platform)
    _containment(lifecycle, platform)


def _run_platform(platform, lifecycle, runner, record, blocked):
    """Run one platform's slots and store its (rows, outcome). Raises SharedFailure to stop the campaign."""
    if platform in blocked:
        # Every platform is listed as blocked, so the runner is never called; this only renders the BLOCKED rows.
        rows = [row for row in camp.execute(runner, blocked_platforms=tuple(camp.PLATFORM_ORDER))
                if row["platform"] == platform]
        record[platform] = (rows, {"state": STATE_BLOCKED, "reason": blocked[platform]})
        return
    others = [other for other in camp.PLATFORM_ORDER if other != platform]
    # Every other platform is stopped first, blocked ones included: a stop is idempotent and removes nothing,
    # and Appwrite shares port 18080 with Supabase, so it must not be left running.
    for other in others:
        _stop(lifecycle, other)
    try:
        _run_trials(platform, lifecycle, runner, record, others)
    finally:
        _stop(lifecycle, platform)


def _run_trials(platform, lifecycle, runner, record, others):
    """Prepare, run this platform's slots, then check its persisted state. Stores (rows, outcome) in record."""
    try:
        _prepare(platform, lifecycle)
    except PlatformFailure as exc:
        record[platform] = (_marked(platform, NOT_RUN_PLATFORM),
                            {"state": STATE_PLATFORM, "phase": exc.phase, "reason": str(exc)})
        return
    done = {}
    try:
        rows = [row for row in camp.execute(_recording(runner, done), blocked_platforms=others)
                if row["platform"] == platform]
    except SharedFailure:
        # Slots that finished keep their status; run_sequence supplies the shared-failure outcome.
        record[platform] = (_partial_rows(platform, done), {})
        raise
    except Exception as exc:  # an unexpected trial error is recorded for this platform, never a crash
        # Finished slots and the trial's own reason are stored before the check, so a shared failure raised by the
        # check keeps both; run_sequence nests the stored outcome under the shared one.
        partial = _partial_rows(platform, done)
        record[platform] = (partial, {"state": STATE_PLATFORM, "phase": "trial", "reason": str(exc)})
        record[platform] = (partial, _outcome_after_crash(lifecycle, platform, str(exc)))
        return
    # Trial rows are stored before the check, so a campaign stop during the check cannot drop them. The pending
    # state is never COMPLETED: only the check's own result can complete a platform.
    record[platform] = (rows, {"state": STATE_CHECK_PENDING})
    record[platform] = (rows, _outcome_after_trials(lifecycle, platform))


def _recording(runner, done):
    """Wraps the runner so each finished slot's status is kept, even when a later slot raises."""
    def record_status(row):
        status = runner(row)
        done[row["mode"]] = status
        return status
    return record_status


def _partial_rows(platform, done):
    """Rows for a platform that stopped early: finished slots keep their status, unfinished planned slots fail."""
    return [dict(cell, status=_partial_status(cell, done)) for cell in _cells(platform)]


def _partial_status(cell, done):
    if cell["status"] != "PLANNED":
        return cell["status"]
    return done.get(cell["mode"], NOT_RUN_PLATFORM)


def _post_workload_check(lifecycle, platform):
    """Canonical persisted-data and authorization check after the workload. Returns None on a pass, else the failure."""
    try:
        _stage("integrity", lifecycle.verify_integrity, platform)
    except PlatformFailure as exc:
        return exc
    return None


def _outcome_after_trials(lifecycle, platform):
    """Completed only when the post-workload check passes; a failed check is never reported as a pass."""
    failure = _post_workload_check(lifecycle, platform)
    if failure is None:
        return {"state": STATE_COMPLETED, "post_workload_integrity": INTEGRITY_PASS}
    return {"state": STATE_INTEGRITY, "phase": failure.phase, "reason": str(failure)}


def _outcome_after_crash(lifecycle, platform, reason):
    """A trial that raised keeps its failure; the post-workload check still runs, so its result is recorded too."""
    failure = _post_workload_check(lifecycle, platform)
    integrity = INTEGRITY_PASS if failure is None else f"FAILED: {failure}"
    return {"state": STATE_PLATFORM, "phase": "trial", "reason": reason, "post_workload_integrity": integrity}


def run_sequence(lifecycle, runner, blocked=BLOCKED_PLATFORMS):
    """Run every platform one at a time. Returns (rows in matrix order, outcome per platform)."""
    record = {}
    stopped_by = None
    for platform in camp.PLATFORM_ORDER:
        if stopped_by is not None:
            record[platform] = (_marked(platform, NOT_RUN_STOPPED), {"state": STATE_NOT_RUN, "reason": stopped_by})
            continue
        try:
            _run_platform(platform, lifecycle, runner, record, blocked)
        except SharedFailure as exc:
            stopped_by = str(exc)
            kept_rows, earlier = record.get(platform, (_marked(platform, NOT_RUN_STOPPED), {}))
            record[platform] = (kept_rows, _shared_outcome(stopped_by, earlier))
    return _assemble(record), {platform: record[platform][1] for platform in camp.PLATFORM_ORDER}


def _shared_outcome(stopped_by, earlier):
    """Shared-failure outcome. Whatever the platform had already recorded is kept whole under platform_outcome."""
    outcome = {"state": STATE_SHARED, "reason": stopped_by}
    if earlier:
        outcome["platform_outcome"] = earlier
    return outcome


def _assemble(record):
    """Rows in the campaign matrix order, each taken from its own platform's result."""
    queues = {platform: iter(record[platform][0]) for platform in camp.PLATFORM_ORDER}
    return [next(queues[cell["platform"]]) for cell in camp.MATRIX]


def campaign_exit_code(outcomes, rows):
    """Zero only when every platform completed and the rows carry no failing status."""
    if any(outcome["state"] != STATE_COMPLETED for outcome in outcomes.values()):
        return 1
    return camp.exit_code_for(rows)
