"""Wait until background seeding and realtime backlog processing have settled.

Settled means: no other active client session, no unpublished outbox events,
no non-terminal jobs, and a realtime event count unchanged across a quiet window.
Unknown job statuses are treated as non-terminal (fail closed).
"""
import json
import time

TERMINAL_JOB_STATUSES = ("completed", "succeeded", "failed", "dead")
QUERY_SESSIONS = ("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                  "AND pid <> pg_backend_pid() AND backend_type = 'client backend' AND state <> 'idle';")
QUERY_OUTBOX = "SELECT count(*) FROM _outbox_events WHERE published_at IS NULL;"
QUERY_JOBS = ("SELECT count(*) FROM _jobs WHERE status IS NULL OR status NOT IN ("
              + ",".join("'" + s + "'" for s in TERMINAL_JOB_STATUSES) + ");")
QUERY_REALTIME = "SELECT count(*) FROM _realtime_events;"
# Pending capture: an rt.capture row not yet armed, or armed but still inside its retention window.
# Narrowing this to unarmed rows was rejected: settle cannot see a committed row not yet fanned out by the frontier.
# Pending release: a row whose commit is not below the frontier (pg_snapshot_xmin) or not yet committed.
QUERY_REALTIME_PENDING = (
    "SELECT count(*) FROM _realtime_events WHERE "
    "(id LIKE 'rt.capture.%' AND (capture_expires_at IS NULL OR capture_expires_at > clock_timestamp())) "
    "OR commit_xid IS NULL OR commit_xid >= pg_snapshot_xmin(pg_current_snapshot());")


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def count(sql, query):
    text = sql(query).strip().splitlines()
    need(len(text) == 1 and text[0].strip().isdigit(), "unexpected count output")
    return int(text[0])


def snapshot(sql):
    return {"active_sessions": count(sql, QUERY_SESSIONS),
            "unpublished_outbox": count(sql, QUERY_OUTBOX),
            "non_terminal_jobs": count(sql, QUERY_JOBS),
            "realtime_events": count(sql, QUERY_REALTIME),
            "realtime_pending": count(sql, QUERY_REALTIME_PENDING)}


def is_settled(first, second):
    return (second["active_sessions"] == 0 and second["unpublished_outbox"] == 0
            and second["non_terminal_jobs"] == 0 and second["realtime_pending"] == 0
            and first["realtime_events"] == second["realtime_events"])


def wait_settled(sql, quiet_seconds=10, timeout_seconds=600, clock=time):
    """Return evidence once settled; raise if not settled before the timeout."""
    deadline = clock.monotonic() + timeout_seconds
    while True:
        first = snapshot(sql)
        clock.sleep(quiet_seconds)
        second = snapshot(sql)
        if is_settled(first, second):
            return {"status": "SETTLED", "quiet_seconds": quiet_seconds,
                    "before": first, "after": second}
        if clock.monotonic() >= deadline:
            raise ValueError("background work did not settle: " + json.dumps(second, sort_keys=True))
