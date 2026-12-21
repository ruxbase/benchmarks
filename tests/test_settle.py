import unittest

import settle


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def fake_sql(values):
    def run(query):
        if "pg_stat_activity" in query:
            return str(values["sessions"]) + "\n"
        if "_outbox_events" in query:
            return str(values["outbox"]) + "\n"
        if "_jobs" in query:
            return str(values["jobs"]) + "\n"
        if "commit_xid" in query:
            return str(values.get("pending", 0)) + "\n"
        return str(values["realtime"]) + "\n"
    return run


class SettleTests(unittest.TestCase):
    def test_idle_and_stable_reports_settled(self):
        evidence = settle.wait_settled(fake_sql({"sessions": 0, "outbox": 0, "jobs": 0, "realtime": 7}),
                                       quiet_seconds=5, clock=FakeClock())
        self.assertEqual(evidence["status"], "SETTLED")

    def test_pending_outbox_never_settles(self):
        with self.assertRaises(ValueError):
            settle.wait_settled(fake_sql({"sessions": 0, "outbox": 3, "jobs": 0, "realtime": 7}),
                                quiet_seconds=5, timeout_seconds=20, clock=FakeClock())

    def test_changing_realtime_backlog_is_not_settled(self):
        values = {"sessions": 0, "outbox": 0, "jobs": 0, "realtime": 1}

        def growing(query):
            if "_realtime_events" in query:
                values["realtime"] += 1
                return str(values["realtime"]) + "\n"
            return fake_sql(values)(query)

        with self.assertRaises(ValueError):
            settle.wait_settled(growing, quiet_seconds=5, timeout_seconds=20, clock=FakeClock())

    def test_pending_realtime_release_work_never_settles(self):
        with self.assertRaises(ValueError):
            settle.wait_settled(fake_sql({"sessions": 0, "outbox": 0, "jobs": 0, "realtime": 7, "pending": 2}),
                                quiet_seconds=5, timeout_seconds=20, clock=FakeClock())

    def test_pending_capture_query_targets_capture_and_release_rules(self):
        q = settle.QUERY_REALTIME_PENDING
        self.assertIn("rt.capture.%", q)
        self.assertIn("capture_expires_at IS NULL", q)
        self.assertIn("pg_snapshot_xmin(pg_current_snapshot())", q)

    def test_armed_capture_inside_retention_still_counts_as_pending(self):
        # Kept conservative: the frontier fan-out state is not visible to settle.
        q = settle.QUERY_REALTIME_PENDING
        self.assertIn("capture_expires_at > clock_timestamp()", q)

    def test_unexpected_count_output_is_refused(self):
        with self.assertRaises(ValueError):
            settle.count(lambda q: "not a number\n", settle.QUERY_OUTBOX)


if __name__ == "__main__":
    unittest.main()
