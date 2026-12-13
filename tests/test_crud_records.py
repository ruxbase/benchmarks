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
