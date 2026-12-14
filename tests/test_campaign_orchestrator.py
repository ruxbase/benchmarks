import copy
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import campaign_orchestrator as c

class OrchestratorTests(unittest.TestCase):
    def new(self):
        return c.new_session(c.plan.PLATFORMS,"a"*32,"1"*40,"2"*40,1000,100000)

    def test_matrix_and_reservations(self):
        j=self.new()
        self.assertEqual(len(j["stages"]),32)
        self.assertEqual(len(j["slots"]),22)
        self.assertEqual(j["competitive_cap_seconds"],7200)
        self.assertEqual(j["diagnostic_reserved_seconds"],2310)
        self.assertEqual(j["diagnostic_cap_seconds"],4230)
        self.assertEqual(j["status"],"ACTIVE")
        self.assertFalse(j["ranked_ready"])
        self.assertEqual(sum(s["state"]=="NOT_EQUIVALENT" for s in j["stages"]),3)
        for s in j["slots"]:
            self.assertLessEqual(s["budget_seconds"],next(x["budget_seconds"] for x in j["stages"]
                if x["platform"]==s["platform"] and x["scenario"]==s["scenario"]))
        self.assertEqual(j["slots"][0]["mode"],"mixed")

    def test_order_and_one_pending(self):
        j=self.new()
        first=c.reserve(j,1001,101000,"b"*32)
        self.assertEqual(first["trial_id"],"b"*32)
        self.assertEqual(first["platform"],"ruxbase")
        with self.assertRaises(ValueError): c.reserve(j,1002,102000,"c"*32)
        c.abort(j,"OPERATOR_ABORTED")
        self.assertEqual(first["state"],"ABORTED")
        self.assertEqual(j["status"],"INCOMPLETE")
        with self.assertRaises(ValueError): c.reserve(j,1003,103000,"c"*32)

    def test_deadline_and_clock_jump(self):
        j=self.new()
        self.assertFalse(c.check_time(j,1000+j["diagnostic_cap_seconds"],100000+j["diagnostic_cap_seconds"]*1000))
        self.assertEqual(j["status"],"INCOMPLETE")
        self.assertEqual(j["stop_reason"],"DEADLINE")
        j=self.new()
        self.assertFalse(c.check_time(j,1001,105000))
        self.assertEqual(j["stop_reason"],"CLOCK_DISCONTINUITY")

    def test_valid_record_keeps_review_and_moves_next(self):
        j=self.new()
        first=c.reserve(j,1001,101000,"b"*32)
        evidence={"platform":first["platform"],"mode":first["mode"],"trial_id":first["trial_id"],
                  "source_commit":"1"*40,"source_tree":"2"*40,"nonce":"a"*32,
                  "host_pair":{"sut_machine":"3"*64,"sut_boot":"4"*64,
                               "generator_machine":"5"*64,"generator_boot":"6"*64},
                  "fixture_sha256":"7"*64,"journal_sha256":"8"*64,"reconciliation_sha256":"9"*64,
                  "start_unix_ms":102000,"end_unix_ms":112000,"workload_elapsed_seconds":20}
        c.accept(j,evidence,1025,125000)
        self.assertEqual(first["state"],"CONTENT_MATCH_REVIEW_REQUIRED")
        self.assertEqual(j["status"],"ACTIVE")
        self.assertEqual(j["competitive_admission"],"HOLD")
        second=c.reserve(j,1026,126000,"c"*32)
        self.assertEqual(second["mode"],"query")

    def test_reject_replay_wrong_fixture_and_overlapping_windows(self):
        j=self.new()
        slot=c.reserve(j,1001,101000,"b"*32)
        ev={"platform":slot["platform"],"mode":slot["mode"],"trial_id":"b"*32,
            "source_commit":"1"*40,"source_tree":"2"*40,"nonce":"a"*32,
            "host_pair":{"sut_machine":"3"*64,"sut_boot":"4"*64,
                         "generator_machine":"5"*64,"generator_boot":"6"*64},
            "fixture_sha256":"7"*64,"journal_sha256":"8"*64,"reconciliation_sha256":"9"*64,
            "start_unix_ms":102000,"end_unix_ms":112000,"workload_elapsed_seconds":20}
        for change in ({"trial_id":"c"*32},{"source_tree":"0"*40},{"start_unix_ms":100000},
                       {"end_unix_ms":126000},{"workload_elapsed_seconds":999}):
            with self.assertRaises(ValueError): c.accept(j,dict(ev,**change),1025,125000)
        c.accept(j,ev,1025,125000)
        nxt=c.reserve(j,1026,126000,"c"*32)
        good=dict(ev,mode=nxt["mode"],trial_id=nxt["trial_id"],start_unix_ms=127000,end_unix_ms=137000,
                  journal_sha256="a"*64,reconciliation_sha256="b"*64)
        for change in ({"fixture_sha256":"0"*64},{"host_pair":dict(ev["host_pair"],sut_boot="0"*64)},
                       {"journal_sha256":"8"*64},{"start_unix_ms":111000}):
            with self.assertRaises(ValueError): c.accept(j,dict(good,**change),1050,150000)

    def test_complete_never_ranked_and_blockers_preserved(self):
        j=self.new()
        for i in range(22):
            tick=1001+i*30
            wall=101000+i*30000
            slot=c.reserve(j,tick,wall,f"{i+1:032x}")
            c.accept(j,{"platform":slot["platform"],"mode":slot["mode"],"trial_id":slot["trial_id"],
                "source_commit":"1"*40,"source_tree":"2"*40,"nonce":"a"*32,
                "host_pair":{"sut_machine":"3"*64,"sut_boot":"4"*64,"generator_machine":"5"*64,"generator_boot":"6"*64},
                "fixture_sha256":"7"*64,"journal_sha256":f"{i+1:064x}","reconciliation_sha256":f"{i+100:064x}",
                "start_unix_ms":wall+1000,"end_unix_ms":wall+11000,"workload_elapsed_seconds":20},tick+25,wall+25000)
        self.assertEqual(j["status"],"DIAGNOSTIC_CONTENT_COMPLETE_REVIEW_REQUIRED")
        self.assertEqual(j["competitive_admission"],"HOLD")
        self.assertFalse(j["ranked_ready"])
        self.assertTrue(all(s["state"] in ("NOT_RUN","NOT_EQUIVALENT") for s in j["stages"]))
        self.assertEqual(j["actual_competitive_workloads"],0)

    def test_lock_and_journal_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            j=self.new()
            with c.lock(root):
                c.runner.save(root,j)
                with self.assertRaises(BlockingIOError):
                    with c.lock(root): pass
            row,_=c.resources.read(root/"campaign.json")
            self.assertEqual(row,j)

    def test_failed_artifact_write_never_advances_slot(self):
        j=self.new()
        slot=c.reserve(j,1001,101000,"b"*32)
        result={"status":"CONTENT_MATCH_REVIEW_REQUIRED","ranked_ready":False}
        evidence={"platform":slot["platform"],"mode":slot["mode"],"trial_id":slot["trial_id"],
                  "source_commit":"1"*40,"source_tree":"2"*40,"nonce":"a"*32,
                  "host_pair":{"sut_machine":"3"*64,"sut_boot":"4"*64,
                               "generator_machine":"5"*64,"generator_boot":"6"*64},
                  "fixture_sha256":"7"*64,"journal_sha256":"8"*64,
                  "reconciliation_sha256":c.runner.digest(result),
                  "start_unix_ms":102000,"end_unix_ms":112000,"workload_elapsed_seconds":20}
        with tempfile.TemporaryDirectory() as d,patch.object(c.v,"private_write",side_effect=OSError("disk full")):
            root=Path(d)
            c.runner.save(root,j)
            with self.assertRaises(OSError): c.persist_record(root,j,evidence,result,1025,125000)
            self.assertEqual(slot["state"],"RESERVED")
            self.assertEqual(c.resources.read(root/"campaign.json")[0]["slots"][0]["state"],"RESERVED")
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            saved=c.persist_record(root,j,evidence,result,1025,125000)
            self.assertEqual(saved["slots"][0]["state"],"CONTENT_MATCH_REVIEW_REQUIRED")
            self.assertEqual(c.runner.digest(c.resources.read(root/("b"*32+".reconciled.json"))[0]),
                             evidence["reconciliation_sha256"])

    def test_reserved_run_has_absolute_deadline_and_no_duplicate_launch(self):
        from types import SimpleNamespace
        j=self.new()
        s=c.reserve(j,1001,101000,"b"*32)
        a=SimpleNamespace(platform=s["platform"],mode=s["mode"],trial_id=s["trial_id"])
        with tempfile.TemporaryDirectory() as d,patch.object(c,"now",side_effect=[(1002,102000),(1025,125000),(1026,126000)]), \
             patch.object(c.trial,"run",return_value={"status":"TIMEOUT","ranked_ready":False}) as run:
            root=Path(d)
            result=c.execute_reserved(root,j,a,root/"native-trial")
            self.assertEqual(result["status"],"TIMEOUT")
            self.assertEqual(run.call_args.kwargs["absolute_deadline"],1111)
            self.assertEqual(j["status"],"INCOMPLETE")
            self.assertEqual(s["execution_state"],"TIMEOUT")
            with self.assertRaises(ValueError): c.execute_reserved(root,j,a,root/"another")
            self.assertEqual(run.call_count,1)

    def test_reserved_run_rejects_wrong_identity(self):
        from types import SimpleNamespace
        j=self.new()
        s=c.reserve(j,1001,101000,"b"*32)
        a=SimpleNamespace(platform="supabase",mode=s["mode"],trial_id=s["trial_id"])
        with tempfile.TemporaryDirectory() as d,patch.object(c,"now",return_value=(1002,102000)), \
             patch.object(c.trial,"run") as run:
            with self.assertRaises(ValueError): c.execute_reserved(Path(d),j,a,Path(d)/"trial")
            run.assert_not_called()

    def test_reservation_rejects_insufficient_campaign_time(self):
        j=self.new()
        end=j["started_monotonic"]+j["diagnostic_cap_seconds"]
        with self.assertRaises(ValueError):
            c.reserve(j,end-2,j["started_unix_ms"]+(j["diagnostic_cap_seconds"]-2)*1000,"b"*32)
        self.assertEqual(j["status"],"INCOMPLETE")
        self.assertEqual(j["stop_reason"],"INSUFFICIENT_REMAINING_BUDGET")
