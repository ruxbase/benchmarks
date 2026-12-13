import unittest
import base64
import json
from urllib.parse import quote
from unittest.mock import patch
import seed_appwrite as a
import dataset


class AppwriteTests(unittest.TestCase):
    def test_table_schema_read_only(self):
        m={"post_count":200,"seed":42}
        spec=a.table_spec("posts",m)
        self.assertEqual(spec["permissions"],[])
        self.assertTrue(spec["rowSecurity"])
        cols={c["key"]:c for c in spec["columns"]}
        self.assertEqual(cols["published"]["type"],"boolean")
        self.assertEqual(cols["n"]["type"],"integer")
        self.assertEqual(cols["tenant_id"]["size"],15)
        self.assertNotIn("id",cols)

    def test_full_typed_match(self):
        r=next(dataset.rows("posts",200,42))
        native={"$id":r["id"],**{k:v for k,v in r.items() if k!="id"}}
        self.assertTrue(a.match(native,r))
        self.assertFalse(a.match(dict(native,published=int(native["published"])),r))
        self.assertFalse(a.match(dict(native,tenant_id="wrong"),r))

    def test_cookie_and_invalid_guard(self):
        self.assertEqual(a.session_cookie([("Set-Cookie","a_session_rbbench-test=abc; HttpOnly")],"rbbench-test"),
                         "a_session_rbbench-test=abc")
        with self.assertRaises(ValueError):
            a.session_cookie([("Set-Cookie","other=abc")],"rbbench-test")
        with patch.object(a.subprocess,"run") as run:
            with self.assertRaises(ValueError):
                a.guard("http://example.com:8080","rbbench-test","rbbench-test")
            run.assert_not_called()

    def test_realtime_session_decodes_cookie_transport_once(self):
        project="rbbench-test"
        user="u00000000000000"
        token=base64.b64encode(json.dumps({"id":user,"secret":"synthetic"},separators=(",",":")).encode()).decode()
        # Exercise an explicitly padded token, as emitted by Store::encode.
        if not token.endswith("="):
            token=base64.b64encode(json.dumps({"id":user,"secret":"syntheticx"},separators=(",",":")).encode()).decode()
        self.assertTrue(token.endswith("="))
        encoded=quote(token,safe="")
        self.assertNotEqual(token,encoded)
        for value in (token,encoded,'"'+encoded+'"'):
            cookie="a_session_"+project+"="+value
            self.assertEqual(a.realtime_session(cookie,project,user),token)
        for value in (quote(encoded,safe=""),"not-base64",quote(token,safe="")+"%ZZ"):
            with self.assertRaisesRegex(ValueError,"invalid Realtime session encoding or identity"):
                a.realtime_session("a_session_"+project+"="+value,project,user)
        with self.assertRaises(ValueError):
            a.realtime_session("a_session_"+project+"="+encoded,project,"different-user")

    def test_credential_classes_never_mixed(self):
        c=a.Client(18080,"rbbench-test",60)
        with patch.object(a.http.client,"HTTPConnection") as conn:
            with self.assertRaises(ValueError):
                c.request("GET","/v1/account",key="test",jwt="test")
            conn.assert_not_called()


if __name__=="__main__":
    unittest.main()
