import json
import base64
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

    def test_supabase_direct_origins_and_gateway_unchanged(self):
        m={"profile":"small","post_count":200,"seed":42}
        row=next(dataset.rows("posts",200,42))
        login={"user":{"email":"bench000@example.invalid"},"access_token":"fake"}
        for direct in (False,True):
            replies=[(200,login,1),(200,[row],2),(200,[],1),(200,[],1),(204,None,1)]
            rest="http://127.0.0.1:18300"
            auth="http://127.0.0.1:18999" if direct else rest
            with patch.object(a,"request",side_effect=replies) as req:
                out=a.probe("supabase",rest,m,0,0,"bench000@example.invalid","secret","anon",
                            supabase_auth_origin=auth if direct else None)
                self.assertEqual(out["status"],"DIAGNOSTIC_PASS")
                calls=req.call_args_list
                self.assertEqual(calls[0].args[:3],(auth,"POST",("/token" if direct else "/auth/v1/token")+"?grant_type=password"))
                self.assertEqual(calls[-1].args[:3],(auth,"POST",("/logout" if direct else "/auth/v1/logout")+"?scope=local"))
                for call in calls[1:4]:
                    self.assertEqual(call.args[0],rest)
                    self.assertTrue(call.args[2].startswith("/bench_posts?" if direct else "/rest/v1/bench_posts?"))

    def test_leak_rejected_and_session_cleanup(self):
        m={"profile":"small","post_count":200,"seed":42}
        row=next(dataset.rows("posts",200,42))
        login={"user":{"email":"bench000@example.invalid"},"access_token":"fake"}
        with patch.object(a,"request",side_effect=[(200,login,1),(200,[row],1),(200,[row],1),(204,None,1)]) as req:
            with self.assertRaises(ValueError):
                a.probe("supabase","http://127.0.0.1:8090",m,0,0,"bench000@example.invalid","secret","anon")
            self.assertEqual(req.call_args.args[2],"/auth/v1/logout?scope=local")

    def test_appwrite_ordinary_jwt_and_cleanup(self):
        m={"profile":"small","post_count":200,"seed":42}
        row=next(dataset.rows("posts",200,42))
        native={"$id":row["id"],**{k:v for k,v in row.items() if k!="id"}}
        identity={"$id":"u00000000000000","email":"bench000@example.invalid"}
        cookie=[("Set-Cookie","a_session_rbbench-test=synthetic; HttpOnly")]
        replies=[(201,{"userId":identity["$id"]},cookie),(200,identity,[]),
                 (201,{"jwt":"synthetic"},[]),(200,native,[]),(404,None,[]),
                 (401,None,[]),(204,None,[])]
        with patch("seed_appwrite.Client.request",side_effect=replies) as req:
            r=a.probe("appwrite","http://127.0.0.1:8090",m,0,0,identity["email"],"secret",appwrite_project="rbbench-test")
            self.assertEqual(r["status"],"DIAGNOSTIC_PASS")
            self.assertEqual(req.call_args.args,("DELETE","/v1/account/sessions/current"))
            self.assertNotIn("secret",json.dumps(r))
            self.assertNotIn("synthetic",json.dumps(r))
            self.assertFalse(any("key" in call.kwargs for call in req.call_args_list))
        replies[3]=(403,None,[])
        with patch("seed_appwrite.Client.request",side_effect=replies[:4]+[(204,None,[])]) as req:
            with self.assertRaises(ValueError):
                a.probe("appwrite","http://127.0.0.1:8090",m,0,0,identity["email"],"secret",appwrite_project="rbbench-test")
            self.assertEqual(req.call_args.args,("DELETE","/v1/account/sessions/current"))

    def test_trailbase_native_id_and_single_refresh_logout(self):
        m={"profile":"small","post_count":200,"seed":42}
        row=next(dataset.rows("posts",200,42))
        native=dict(row,id=1,logical_id=row["id"],published=int(row["published"]))
        email="bench000@example.invalid"
        payload=base64.urlsafe_b64encode(json.dumps({"email":email}).encode()).decode().rstrip("=")
        token="x."+payload+".x"
        login={"auth_token":token,"refresh_token":"synthetic-refresh"}
        replies=[(200,login,1),(200,native,2),(404,None,1),(401,None,1),(200,None,1)]
        with patch.object(a,"request",side_effect=replies) as req:
            r=a.probe("trailbase","http://127.0.0.1:8090",m,0,0,email,"secret")
            self.assertEqual(r["status"],"DIAGNOSTIC_PASS")
            self.assertEqual(req.call_args.args[1:3],("POST","/api/auth/v1/logout"))
            self.assertEqual(req.call_args.args[4],{"refresh_token":"synthetic-refresh"})
            self.assertNotIn("synthetic-refresh",json.dumps(r))
        self.assertFalse(a.matching("trailbase",dict(native,id=2),row))
        self.assertFalse(a.matching("trailbase",dict(native,published=2),row))
        with patch.object(a,"request",side_effect=[(200,login,1),(200,native,2),(200,native,1),(200,None,1)]) as req:
            with self.assertRaises(ValueError):
                a.probe("trailbase","http://127.0.0.1:8090",m,0,0,email,"secret")
            self.assertEqual(req.call_args.args[1:3],("POST","/api/auth/v1/logout"))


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
