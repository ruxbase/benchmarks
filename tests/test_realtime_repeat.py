import unittest
from unittest.mock import patch
import realtime_repeat as r


class RepeatRealtimeTests(unittest.TestCase):
    def good(self,receipt,deadline):
        receipt.update(status="DIAGNOSTIC_PASS",acknowledged_mutations=4,expected_pairs=6,received_pairs=6,
                       missing=0,duplicates=0,unexpected=0,restored_posts=2,
                       frames_by_subscriber={"A1":2,"A2":2,"B1":2})

    def test_exact_aggregate_and_fail_stop(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            evidence=r.run("ruxbase",self.good,{})
            self.assertEqual(evidence["status"],"DIAGNOSTIC_PASS")
            self.assertEqual((evidence["completed_rounds"],evidence["acknowledged_mutations"],
                              evidence["received_pairs"],evidence["restored_posts"]),(3,12,18,6))
            self.assertFalse(evidence["ranked_ready"])
            for flaw in ("missing","duplicates","unexpected","restored_posts","frames_by_subscriber"):
                evidence={}
                count=0
                def probe(receipt,deadline):
                    nonlocal count
                    count+=1
                    self.good(receipt,deadline)
                    if count==2:
                        receipt[flaw]=1
                with self.assertRaises(ValueError):
                    r.run("ruxbase",probe,evidence)
                self.assertEqual(evidence["status"],"INCOMPLETE")
                self.assertEqual([x["status"] for x in evidence["rounds"]],["PASS","INCOMPLETE","NOT_RUN"])
                self.assertEqual(evidence["received_pairs"],6)

    def test_no_false_equivalence_for_appwrite(self):
        def probe(receipt,deadline):
            self.good(receipt,deadline)
            receipt.update(frames_by_subscriber={"A1":2,"A2":2,"B1":2,"anon":0},
                           ready_subscribers=3,ready_anonymous_observer=1,
                           producer="ordinary_owner",native_mixed_enabled=False)
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            with self.assertRaises(ValueError):
                r.run("appwrite",probe,{})

    def test_supabase_requires_restore_drain_and_close(self):
        def good(receipt,deadline):
            self.good(receipt,deadline)
            receipt.update(frames_by_subscriber={"A1":2,"A2":2,"B1":2,"anon":0},
                           ready_subscribers=3,ready_anonymous_observer=1,
                           restore_expected_pairs=3,restore_received_frames=3,
                           restore_received_pairs=3,closed_subscribers=4,stream_failures=[])
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            self.assertEqual(r.run("supabase",good,{})["completed_rounds"],3)
            for field in ("restore_expected_pairs","restore_received_frames","restore_received_pairs",
                          "closed_subscribers","stream_failures"):
                evidence={}
                def bad(receipt,deadline):
                    good(receipt,deadline)
                    receipt.pop(field)
                with self.assertRaises(ValueError):
                    r.run("supabase",bad,evidence)
                self.assertEqual(evidence["completed_rounds"],0)
                self.assertEqual(evidence["rounds"][1]["status"],"NOT_RUN")
