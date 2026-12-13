import json
import unittest
from unittest.mock import patch
import crud_records as c


class CrudTests(unittest.TestCase):
    def test_fixture_policies(self):
        self.assertIn("WITH CHECK",c.PG_SCHEMA)
        self.assertNotIn("GRANT UPDATE",c.PG_SCHEMA)
        self.assertNotIn("SECURITY DEFINER",c.PG_SCHEMA)
        self.assertIn("FOREIGN KEY(tenant_id,author_id)",c.SQLITE_SCHEMA)
        self.assertIn("acl_authenticated: [CREATE, READ, DELETE]",c.trailbase_config())
        self.assertIsNone(c.ruxbase_schema("tenant","user")["updateRule"])
        self.assertNotIn("appwrite",c.SUPPORTED)

    def test_lifecycle_and_persisted_denial(self):
        for leak in (False,True):
            with self.subTest(leak=leak):
                rows=[]
                evidence={}
                def api(origin,method,path,headers,body=None):
                    actor=headers.get("Authorization")
                    if method=="POST":
                        allowed=actor=="owner" and body["author_id"]=="u00000000000000" and body["tenant_id"]=="t00000000000000"
                        if allowed or leak:
                            rows.append(dict(body))
                        return (200,dict(body),1) if allowed else (403,None,1)
                    if method=="GET":
                        return (200,dict(rows[0]),1) if rows and actor in ("owner","peer") else (404,None,1)
                    if method=="DELETE" and actor=="owner":
                        rows.clear()
                        return 204,None,1
                    return 404,None,1
                with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(c.auth_probe,"request",side_effect=api):
                    args=("ruxbase","http://127.0.0.1:18090",["owner","peer","foreign"],lambda:list(rows),evidence)
                    if leak:
                        with self.assertRaises(ValueError):
                            c.run(*args)
                        self.assertEqual(evidence["status"],"INCOMPLETE")
                        self.assertEqual(evidence["cleanup"],"FAIL")
                    else:
                        c.run(*args)
                        self.assertEqual(evidence["status"],"DIAGNOSTIC_PASS")
                        self.assertEqual((evidence["created"],evidence["read_verified"],evidence["deleted"],
                                          evidence["create_denied"],evidence["read_denied"],evidence["delete_denied"]),(1,2,1,4,2,3))
                        self.assertEqual(evidence["cleanup"],"PASS")
                        self.assertNotIn("Authorization",json.dumps(evidence))


    def test_trailbase_delete_plain_text_and_exact_ack(self):
        for ack in (b"deleted",b"unexpected"):
            with self.subTest(ack=ack):
                rows=[]
                def api(origin,method,path,headers,body=None,*,raw_success=False):
                    actor=headers.get("Authorization")
                    if method=="POST":
                        if actor=="Bearer owner" and body["tenant_id"]=="t00000000000000" and body["author_id"]=="u00000000000000":
                            rows.append(dict(body,id=1))
                            return 200,{"ids":["1"]},1
                        return 403,None,1
                    if method=="GET":
                        return (200,dict(rows[0]),1) if rows and actor in ("Bearer owner","Bearer peer") else (403,None,1)
                    self.assertTrue(raw_success)
                    if actor=="Bearer owner":
                        rows.clear()
                        return 200,ack,1
                    return 403,None,1
                evidence={}
                with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(c.auth_probe,"request",side_effect=api):
                    args=("trailbase","http://127.0.0.1:18400",["owner","peer","foreign"],lambda:list(rows),evidence)
                    if ack==b"deleted":
                        self.assertEqual(c.run(*args)["status"],"DIAGNOSTIC_PASS")
                    else:
                        with self.assertRaises(ValueError):
                            c.run(*args)
                        self.assertEqual(evidence["status"],"INCOMPLETE")
                    self.assertEqual(evidence["cleanup"],"PASS")

    def test_http_raw_success_opt_in(self):
        from unittest.mock import MagicMock
        response=MagicMock()
        response.status=200
        response.read.return_value=b"deleted"
        connection=MagicMock()
        connection.getresponse.return_value=response
        with patch.object(c.auth_probe.http.client,"HTTPConnection",return_value=connection):
            self.assertEqual(c.auth_probe.request("http://127.0.0.1:18400","DELETE","/record",{},raw_success=True)[1],b"deleted")
            with self.assertRaises(json.JSONDecodeError):
                c.auth_probe.request("http://127.0.0.1:18400","GET","/record",{})
