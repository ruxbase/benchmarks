import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import dataset
import auth_probe as a
import report


class AuthTests(unittest.TestCase):
    def test_ruxbase_and_supabase_contract(self):
        m={"profile":"small","post_count":200,"seed":42}
        row=next(dataset.rows("posts",200,42))
        for platform in ("ruxbase","supabase"):
            identity={"email":"bench000@example.invalid","id":"u00000000000000","collectionName":"bench_users"}
            login={"record":identity,"token":"fake"} if platform=="ruxbase" else {"user":identity,"access_token":"fake"}
            responses=[(200,login,1.0),(200,row if platform=="ruxbase" else [row],2.0),(404,None,1.0),(404,None,1.0)]
            if platform=="supabase": responses.append((204,None,1.0))
            with patch.object(a,"request",side_effect=responses) as req:
                result=a.probe(platform,"http://127.0.0.1:8090",m,0,0,identity["email"],"secret","anon")
                self.assertEqual(result["status"],"DIAGNOSTIC_PASS")
                self.assertFalse(result["ranked_ready"])
                self.assertNotIn("secret",json.dumps(result))
                if platform=="supabase":
                    self.assertEqual(req.call_args.args[2],"/auth/v1/logout?scope=local")

    def test_leak_rejected_and_session_cleanup(self):
        m={"profile":"small","post_count":200,"seed":42}
        row=next(dataset.rows("posts",200,42))
        login={"user":{"email":"bench000@example.invalid"},"access_token":"fake"}
        with patch.object(a,"request",side_effect=[(200,login,1),(200,[row],1),(200,[row],1),(204,None,1)]) as req:
            with self.assertRaises(ValueError):
                a.probe("supabase","http://127.0.0.1:8090",m,0,0,"bench000@example.invalid","secret","anon")
            self.assertEqual(req.call_args.args[2],"/auth/v1/logout?scope=local")


class ReportTests(unittest.TestCase):
    def receipt(self):
        return {"ranked_ready":False,"kind":"POINT_READ_DIAGNOSTIC","mode":"read","platform":"ruxbase","rate":10,"seconds":10,"repeat":1,"tenant":0,"fixture":{"seed":42},"status":"DIAGNOSTIC_PASS","trials":[{"trial":1,"status":"DIAGNOSTIC_PASS","exit_code":0,"counts":{"valid":101,"invalid":0,"dropped":0,"iterations":101,"within_slo":100},"latency_ms":{"count":101,"p(50)":1,"p(95)":2,"p(99)":3}}]}

    def test_combine_and_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"a.json"
            p.write_text(json.dumps(self.receipt()))
            r=report.combine([p])
            self.assertIsNone(r["ranking"])
            self.assertEqual(r["groups"][0]["goodput_ops_s"]["median"],10.1)
            with self.assertRaises(ValueError): report.combine([p,p])

    def test_false_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"a.json"
            r=self.receipt()
            r["trials"][0]["counts"]["invalid"]=1
            r["trials"][0]["counts"]["valid"]=100
            r["trials"][0]["latency_ms"]["count"]=100
            p.write_text(json.dumps(r))
            with self.assertRaises(ValueError): report.combine([p])

    def test_failure_not_averaged(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"a.json"
            r=self.receipt()
            r["status"]="FAIL"
            r["repeat"]=2
            r["trials"]=[{"trial":1,"status":"TIMEOUT"}]
            p.write_text(json.dumps(r))
            out=report.combine([p])
            self.assertEqual([x["status"] for x in out["rows"]],["TIMEOUT","NOT_RUN"])
            self.assertNotIn("goodput_ops_s",out["groups"][0])
            self.assertNotIn("goodput_ops_s",out["rows"][0])


if __name__=="__main__":
    unittest.main()
