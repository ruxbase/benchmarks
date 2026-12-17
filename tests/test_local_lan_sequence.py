"""TDD for the sequential LOCAL_BARE_METAL_LAN platform lifecycle.

One platform is active at a time. Shared failures (infrastructure-wide) stop the campaign;
platform failures are recorded for that platform and the next platform still runs.
"""

import unittest

import local_lan_campaign as camp
import local_lan_sequence as seq


class FakeLifecycle:
    """Records every lifecycle call. `fail` maps (call, platform-or-None) to an exception."""

    def __init__(self, fail=None, problems=None):
        self.calls = []
        self.fail = fail or {}
        self.problems = problems or {}

    def _call(self, name, platform=None):
        self.calls.append((name, platform))
        exc = self.fail.get((name, platform)) or self.fail.get((name, None))
        if exc is not None:
            raise exc

    def stop(self, platform):
        self._call("stop", platform)

    def start(self, platform):
        self._call("start", platform)

    def verify_identity(self, platform):
        self._call("identity", platform)

    def verify_slice(self):
        self._call("slice")

    def verify_placement(self, platform):
        self._call("placement", platform)

    def verify_bindings(self, platform):
        return None

    def wait_ready(self, platform):
        return None

    def verify_fixture(self, platform):
        self._call("fixture", platform)

    def contained(self, platform):
        self._call("contained", platform)
        return self.problems.get(platform, {"platform": [], "shared": []})

    def verify_integrity(self, platform):
        self._call("integrity", platform)

    def started(self):
        return [platform for name, platform in self.calls if name == "start"]


class FakeRunner:
    def __init__(self, statuses=None):
        self.calls = []
        self.statuses = statuses or {}

    def __call__(self, row):
        self.calls.append((row["platform"], row["mode"]))
        if row["mode"] in ("auth", "realtime"):
            return camp.HARNESS_PENDING
        return self.statuses.get((row["platform"], row["mode"]), camp.DIAGNOSTIC_STATUS)


NO_BLOCKS = {}


def run(lifecycle=None, runner=None, blocked=NO_BLOCKS):
    lifecycle = lifecycle or FakeLifecycle()
    runner = runner or FakeRunner()
    rows, outcomes = seq.run_sequence(lifecycle, runner, blocked=blocked)
    return rows, outcomes, lifecycle, runner


def statuses_for(rows, platform):
    return {row["mode"]: row["status"] for row in rows if row["platform"] == platform}


class SequenceOrderTests(unittest.TestCase):
    def test_platforms_start_one_at_a_time_in_the_declared_order(self):
        _, _, lifecycle, _ = run()
        self.assertEqual(lifecycle.started(), list(camp.PLATFORM_ORDER))

    def test_every_other_platform_is_stopped_before_each_start(self):
        _, _, lifecycle, _ = run()
        calls = lifecycle.calls
        for platform in camp.PLATFORM_ORDER:
            start_index = calls.index(("start", platform))
            before = calls[:start_index][-len(camp.PLATFORM_ORDER):]
            for other in camp.PLATFORM_ORDER:
                if other != platform:
                    self.assertIn(("stop", other), before, f"{other} not stopped before {platform}")

    def test_active_platform_is_stopped_after_its_run(self):
        _, _, lifecycle, _ = run()
        for platform in camp.PLATFORM_ORDER:
            start = lifecycle.calls.index(("start", platform))
            self.assertIn(("stop", platform), lifecycle.calls[start:])


class SequenceRowTests(unittest.TestCase):
    def test_eleven_eligible_slots_are_measured_and_harness_rows_are_pending(self):
        rows, _, _, runner = run()
        measured = [call for call in runner.calls if call[1] not in ("auth", "realtime")]
        self.assertEqual(len(measured), 11)
        harness = {row["status"] for row in rows if row["mode"] in ("auth", "realtime")}
        self.assertEqual(harness - camp.EXCLUDED_STATUSES, {camp.HARNESS_PENDING})

    def test_rows_come_back_once_per_matrix_cell_in_matrix_order(self):
        rows, _, _, _ = run()
        self.assertEqual([(r["platform"], r["mode"]) for r in rows],
                         [(c["platform"], c["mode"]) for c in camp.MATRIX])

    def test_appwrite_mixed_stays_not_equivalent(self):
        rows, _, _, runner = run()
        self.assertEqual(statuses_for(rows, "appwrite")["mixed"], "NOT_EQUIVALENT")
        self.assertNotIn(("appwrite", "mixed"), runner.calls)


class PlatformFailureTests(unittest.TestCase):
    def test_start_failure_records_that_platform_and_the_next_one_still_runs(self):
        lifecycle = FakeLifecycle(fail={("start", "supabase"): RuntimeError("compose up failed")})
        rows, outcomes, _, runner = run(lifecycle)
        self.assertEqual(outcomes["supabase"]["state"], "PLATFORM_FAILED")
        self.assertEqual(outcomes["supabase"]["phase"], "start")
        planned = {mode: status for mode, status in statuses_for(rows, "supabase").items() if mode in ("read", "query", "mixed")}
        self.assertEqual(set(planned.values()), {seq.NOT_RUN_PLATFORM})
        self.assertFalse(any(platform == "supabase" for platform, _ in runner.calls))
        self.assertEqual(outcomes["appwrite"]["state"], "COMPLETED")
        self.assertIn(("appwrite", "read"), runner.calls)

    def test_identity_failure_runs_no_trials_for_that_platform(self):
        lifecycle = FakeLifecycle(fail={("identity", "appwrite"): ValueError("image id changed")})
        _, outcomes, _, runner = run(lifecycle)
        self.assertEqual(outcomes["appwrite"]["phase"], "identity")
        self.assertFalse(any(platform == "appwrite" for platform, _ in runner.calls))

    def test_placement_failure_is_confined_to_its_platform(self):
        lifecycle = FakeLifecycle(fail={("placement", "trailbase"): ValueError("container outside slice")})
        _, outcomes, _, _ = run(lifecycle)
        self.assertEqual(outcomes["trailbase"]["state"], "PLATFORM_FAILED")
        self.assertEqual(outcomes["ruxbase"]["state"], "COMPLETED")

    def test_platform_containment_problem_is_a_platform_failure(self):
        lifecycle = FakeLifecycle(problems={"ruxbase": {"platform": ["approved port 18090 not reachable"], "shared": []}})
        _, outcomes, _, runner = run(lifecycle)
        self.assertEqual(outcomes["ruxbase"]["state"], "PLATFORM_FAILED")
        self.assertFalse(any(platform == "ruxbase" for platform, _ in runner.calls))

    def test_active_platform_is_still_stopped_after_a_failed_start(self):
        lifecycle = FakeLifecycle(fail={("start", "supabase"): RuntimeError("boom")})
        run(lifecycle)
        self.assertIn(("stop", "supabase"), lifecycle.calls)


class SharedFailureTests(unittest.TestCase):
    def test_slice_failure_stops_the_campaign_before_any_platform_starts(self):
        lifecycle = FakeLifecycle(fail={("slice", None): RuntimeError("cpu.max is MISSING")})
        rows, outcomes, lifecycle, runner = run(lifecycle)
        self.assertEqual(outcomes["ruxbase"]["state"], "SHARED_FAILURE")
        self.assertEqual(lifecycle.started(), [])
        self.assertEqual(runner.calls, [])
        for platform in camp.PLATFORM_ORDER[1:]:
            self.assertEqual(outcomes[platform]["state"], "NOT_RUN")
        for platform in camp.PLATFORM_ORDER[1:]:
            planned = {s for s in statuses_for(rows, platform).values()
                       if s not in camp.EXCLUDED_STATUSES and s != camp.HARNESS_PENDING}
            self.assertEqual(planned, {seq.NOT_RUN_STOPPED})

    def test_forbidden_port_reachable_is_infrastructure_wide(self):
        problems = {"ruxbase": {"platform": [], "shared": ["forbidden port 5432 reachable"]}}
        _, outcomes, lifecycle, _ = run(FakeLifecycle(problems=problems))
        self.assertEqual(outcomes["ruxbase"]["state"], "SHARED_FAILURE")
        self.assertEqual(lifecycle.started(), ["ruxbase"])

    def test_failure_to_stop_another_platform_stops_the_campaign_before_any_start(self):
        lifecycle = FakeLifecycle(fail={("stop", "supabase"): RuntimeError("still listening")})
        _, outcomes, lifecycle, _ = run(lifecycle)
        self.assertEqual(outcomes["ruxbase"]["state"], "SHARED_FAILURE")
        self.assertEqual(lifecycle.started(), [])
        self.assertEqual(outcomes["appwrite"]["state"], "NOT_RUN")

    def test_trial_evidence_survives_a_failed_stop_of_its_own_platform(self):
        lifecycle = FakeLifecycle(fail={("stop", "ruxbase"): RuntimeError("cannot stop")})
        rows, outcomes, _, _ = run(lifecycle)
        self.assertEqual(outcomes["ruxbase"]["state"], "SHARED_FAILURE")
        self.assertEqual(statuses_for(rows, "ruxbase")["read"], camp.DIAGNOSTIC_STATUS)


class IntegrityTests(unittest.TestCase):
    def test_integrity_failure_keeps_the_trial_rows_and_the_campaign_continues(self):
        lifecycle = FakeLifecycle(fail={("integrity", "ruxbase"): ValueError("digest changed")})
        rows, outcomes, _, _ = run(lifecycle)
        self.assertEqual(outcomes["ruxbase"]["state"], "INTEGRITY_FAILED")
        self.assertEqual(statuses_for(rows, "ruxbase")["read"], camp.DIAGNOSTIC_STATUS)
        self.assertEqual(outcomes["supabase"]["state"], "COMPLETED")


class CrashingRunner(FakeRunner):
    """Raises from one planned slot, as an unexpected driver error would."""

    def __call__(self, row):
        if (row["platform"], row["mode"]) == ("ruxbase", "query"):
            raise RuntimeError("k6 driver crashed")
        return super().__call__(row)


class PostWorkloadIntegrityTests(unittest.TestCase):
    def test_integrity_is_checked_before_each_platform_stops(self):
        _, _, lifecycle, _ = run()
        for platform in camp.PLATFORM_ORDER:
            checked = lifecycle.calls.index(("integrity", platform))
            self.assertLess(checked, lifecycle.calls.index(("stop", platform), checked))

    def test_a_completed_platform_records_that_its_integrity_check_passed(self):
        _, outcomes, _, _ = run()
        self.assertEqual(outcomes["ruxbase"], {"state": "COMPLETED", "post_workload_integrity": "PASS"})

    def test_a_crashed_trial_still_gets_its_integrity_check_before_stop(self):
        _, outcomes, lifecycle, _ = run(runner=CrashingRunner())
        checked = lifecycle.calls.index(("integrity", "ruxbase"))
        self.assertLess(checked, lifecycle.calls.index(("stop", "ruxbase"), checked))
        self.assertEqual(outcomes["ruxbase"]["state"], seq.STATE_PLATFORM)
        self.assertEqual(outcomes["ruxbase"]["post_workload_integrity"], "PASS")

    def test_a_failed_integrity_check_after_a_crash_keeps_both_failures(self):
        lifecycle = FakeLifecycle(fail={("integrity", "ruxbase"): ValueError("persisted row mismatch")})
        _, outcomes, _, _ = run(lifecycle, CrashingRunner())
        self.assertEqual(outcomes["ruxbase"]["state"], seq.STATE_PLATFORM)
        self.assertEqual(outcomes["ruxbase"]["post_workload_integrity"], "FAILED: persisted row mismatch")
        self.assertEqual(outcomes["ruxbase"]["reason"], "k6 driver crashed")

    def test_a_platform_whose_integrity_check_fails_is_never_completed(self):
        lifecycle = FakeLifecycle(fail={("integrity", "trailbase"): ValueError("digest changed")})
        rows, outcomes, _, _ = run(lifecycle)
        self.assertNotEqual(outcomes["trailbase"]["state"], seq.STATE_COMPLETED)
        self.assertNotEqual(seq.campaign_exit_code(outcomes, rows), 0)


class SharedCrashingRunner(FakeRunner):
    """Raises a shared failure from one planned slot, as an infrastructure fault would."""

    def __call__(self, row):
        if (row["platform"], row["mode"]) == ("ruxbase", "query"):
            raise seq.SharedFailure("slice went away")
        return super().__call__(row)


class CompletedSlotTests(unittest.TestCase):
    """Slots that finished before a crash or shared failure keep their status; only unfinished slots are failed."""

    def test_slots_completed_before_a_crash_keep_their_status(self):
        rows, _, _, _ = run(runner=CrashingRunner())
        self.assertEqual(statuses_for(rows, "ruxbase")["read"], camp.DIAGNOSTIC_STATUS)
        self.assertEqual(statuses_for(rows, "ruxbase")["query"], seq.NOT_RUN_PLATFORM)

    def test_slots_completed_before_a_shared_failure_keep_their_status(self):
        rows, outcomes, _, _ = run(runner=SharedCrashingRunner())
        self.assertEqual(outcomes["ruxbase"]["state"], seq.STATE_SHARED)
        self.assertEqual(statuses_for(rows, "ruxbase")["read"], camp.DIAGNOSTIC_STATUS)

    def test_a_shared_failure_from_the_check_after_a_crash_keeps_completed_slots(self):
        lifecycle = FakeLifecycle(fail={("integrity", "ruxbase"): seq.SharedFailure("slice went away")})
        rows, outcomes, _, _ = run(lifecycle, CrashingRunner())
        self.assertEqual(outcomes["ruxbase"]["state"], seq.STATE_SHARED)
        self.assertEqual(outcomes["ruxbase"]["platform_outcome"]["reason"], "k6 driver crashed")
        self.assertEqual(statuses_for(rows, "ruxbase")["read"], camp.DIAGNOSTIC_STATUS)


class SharedOutcomeTests(unittest.TestCase):
    """A shared stop keeps whatever the platform had already recorded, nested whole under platform_outcome."""

    def test_an_integrity_failure_survives_a_shared_failure_at_the_stop(self):
        lifecycle = FakeLifecycle(fail={("integrity", "ruxbase"): ValueError("persisted row mismatch"),
                                        ("stop", "ruxbase"): seq.SharedFailure("slice went away")})
        _, outcomes, _, _ = run(lifecycle)
        self.assertEqual(outcomes["ruxbase"]["state"], seq.STATE_SHARED)
        self.assertEqual(outcomes["ruxbase"]["platform_outcome"]["state"], seq.STATE_INTEGRITY)
        self.assertEqual(outcomes["ruxbase"]["platform_outcome"]["reason"], "persisted row mismatch")

    def test_a_prepare_failure_is_kept_as_a_prepare_failure(self):
        lifecycle = FakeLifecycle(fail={("identity", "ruxbase"): ValueError("wrong identity"),
                                        ("stop", "ruxbase"): seq.SharedFailure("slice went away")})
        _, outcomes, _, _ = run(lifecycle)
        self.assertEqual(outcomes["ruxbase"]["state"], seq.STATE_SHARED)
        self.assertEqual(outcomes["ruxbase"]["platform_outcome"]["phase"], "identity")

    def test_a_shared_failure_from_the_check_is_never_reported_as_completed(self):
        lifecycle = FakeLifecycle(fail={("integrity", "ruxbase"): seq.SharedFailure("slice went away")})
        _, outcomes, _, _ = run(lifecycle)
        self.assertEqual(outcomes["ruxbase"]["state"], seq.STATE_SHARED)
        self.assertEqual(outcomes["ruxbase"]["platform_outcome"]["state"], seq.STATE_CHECK_PENDING)


class ExitCodeTests(unittest.TestCase):
    def test_pending_harness_rows_keep_the_campaign_from_reporting_success(self):
        rows, outcomes, _, _ = run()
        self.assertNotEqual(seq.campaign_exit_code(outcomes, rows), 0)



class ReadinessBlockedTests(unittest.TestCase):
    def test_appwrite_is_recorded_blocked_without_any_start_or_trial(self):
        rows, outcomes, lifecycle, runner = run(blocked=seq.BLOCKED_PLATFORMS)
        self.assertEqual(outcomes["appwrite"]["state"], seq.STATE_BLOCKED)
        self.assertNotIn("appwrite", lifecycle.started())
        self.assertFalse(any(platform == "appwrite" for platform, _ in runner.calls))
        appwrite = statuses_for(rows, "appwrite")
        self.assertEqual(appwrite["read"], "BLOCKED")
        self.assertEqual(appwrite["query"], "BLOCKED")

    def test_the_blocked_reason_keeps_the_measured_readiness_numbers(self):
        _, outcomes, _, _ = run(blocked=seq.BLOCKED_PLATFORMS)
        reason = outcomes["appwrite"]["reason"]
        for fact in ("856 valid", "144 dropped", "1571 ms", "809 valid", "191 dropped", "2264 ms",
                     "rehearsal-appwrite-read-100-20261217T115853Z",
                     "rehearsal-appwrite-query-100-20261217T115906Z",
                     "rehearsal-appwrite-read-100-20261217T113448Z"):
            self.assertIn(fact, reason)

    def test_blocked_appwrite_is_stopped_as_a_safety_step_but_never_started(self):
        _, _, lifecycle, _ = run(blocked=seq.BLOCKED_PLATFORMS)
        self.assertIn(("stop", "appwrite"), lifecycle.calls)
        self.assertNotIn("appwrite", lifecycle.started())

    def test_blocking_appwrite_does_not_stop_the_other_platforms(self):
        _, outcomes, _, _ = run(blocked=seq.BLOCKED_PLATFORMS)
        for platform in ("ruxbase", "supabase", "trailbase"):
            self.assertEqual(outcomes[platform]["state"], seq.STATE_COMPLETED)


class PrepareOrderTests(unittest.TestCase):
    def test_endpoint_readiness_is_proven_before_the_fixture_is_read(self):
        calls = []

        class Recorder:
            def __getattr__(self, name):
                if name == "contained":
                    return lambda platform: calls.append(name) or {"platform": [], "shared": []}
                return lambda *args: calls.append(name)

        seq._prepare("ruxbase", Recorder())
        self.assertLess(calls.index("wait_ready"), calls.index("verify_fixture"))
        self.assertLess(calls.index("wait_ready"), calls.index("verify_bindings"))


class TrialErrorTests(unittest.TestCase):
    def test_an_unexpected_trial_error_is_recorded_for_its_platform_and_the_campaign_continues(self):
        class RaisingRunner(FakeRunner):
            def __call__(self, row):
                if row["platform"] == "supabase" and row["mode"] == "read":
                    raise RuntimeError("driver bug")
                return super().__call__(row)

        rows, outcomes, _, _ = run(runner=RaisingRunner())
        self.assertEqual(outcomes["supabase"]["state"], "PLATFORM_FAILED")
        self.assertEqual(outcomes["supabase"]["phase"], "trial")
        self.assertEqual(outcomes["trailbase"]["state"], "COMPLETED")
        self.assertEqual(len(rows), len(camp.MATRIX))


if __name__ == "__main__":
    unittest.main()
