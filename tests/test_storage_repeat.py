import unittest
from unittest.mock import patch
import storage_repeat as s


class StorageRepeatTests(unittest.TestCase):
    def good(self,platform):
        return dict(s.CONTRACTS[platform],status="DIAGNOSTIC_PASS",file_bytes=len(s.DATA),
                    file_sha256=s.DIGEST,download_verified=True,
                    single_operation_ms={key:1.0 for key in
                        (("create_with_upload","update","download","delete") if platform=="ruxbase"
                         else ("upload","download","delete"))})

    def test_exact_all_platforms(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            for platform in s.CONTRACTS:
                e=s.run(platform,lambda r,d:r.update(self.good(platform)),{})
                self.assertEqual(e["status"],"DIAGNOSTIC_PASS")
                self.assertEqual((e["uploads"],e["verified_downloads"],e["deletes"],e["cleanup_rounds"]),(3,3,3,3))
                self.assertEqual(e["uploaded_bytes"],196608)
                self.assertFalse(e["ranked_ready"])

    def test_fail_stop_partial_receipt(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            for flaw in ("file_sha256","cleanup","peer_download_verified","denied_deletes","single_operation_ms"):
                evidence={}
                calls=0
                def probe(r,d):
                    nonlocal calls
                    calls+=1
                    r.update(self.good("trailbase"))
                    if calls==2:
                        r.pop(flaw)
                with self.assertRaises(ValueError):
                    s.run("trailbase",probe,evidence)
                self.assertEqual(evidence["status"],"INCOMPLETE")
                self.assertEqual([r["status"] for r in evidence["rounds"]],["PASS","INCOMPLETE","NOT_RUN"])
                self.assertEqual(evidence["uploads"],1)

    def test_strict_counters_and_deadline(self):
        for key,value in (("uploaded",True),("file_bytes",65536.0),("download_verified",1),
                          ("single_operation_ms",{"upload":float("nan"),"download":1,"delete":1})):
            r=self.good("appwrite")
            r[key]=value
            with self.assertRaises(ValueError):
                s.validate("appwrite",r)
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            with patch("storage_repeat.time.monotonic",side_effect=[0,0,0,121,121,121]):
                e={}
                with self.assertRaises(ValueError):
                    s.run("appwrite",lambda r,d:r.update(self.good("appwrite")),e)
                self.assertEqual(e["completed_rounds"],0)
                self.assertEqual(e["status"],"INCOMPLETE")

    def test_no_non_hosted_execution(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"self-hosted"}):
            with self.assertRaises(ValueError):
                s.run("ruxbase",lambda r,d:self.fail("unexpected probe"),{})
