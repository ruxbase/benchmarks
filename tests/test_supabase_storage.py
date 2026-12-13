import unittest
from unittest.mock import patch
import supabase_storage as s


class SupabaseStorageTests(unittest.TestCase):
    def test_policy_scope_and_fixture(self):
        self.assertEqual(len(s.DATA),65536)
        self.assertIn("TO authenticated",s.POLICIES)
        self.assertIn("split_part(name,'/',1)",s.POLICIES)
        self.assertIn("owner_id = (select auth.uid())::text",s.POLICIES)
        self.assertNotIn("FOR UPDATE",s.POLICIES)
        self.assertNotIn("SECURITY DEFINER",s.POLICIES)
        self.assertRegex(s.object_name("t"+"0"*14),r"^t0{14}/f[0-9a-f]{14}\.bin$")
        with self.assertRaises(ValueError):
            s.object_name("../foreign")

    def test_refuse_non_hosted_before_network(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false","RUNNER_ENVIRONMENT":"self-hosted"}):
            with self.assertRaises(ValueError):
                s.probe(None,None,None,None,None,None,None,None,None,{})

    def test_gateway_storage_uses_only_fixed_origin_and_credential_class(self):
        from unittest.mock import MagicMock
        conn=MagicMock()
        response=conn.getresponse.return_value
        response.status=200
        response.read.return_value=b"payload"
        with patch.object(s.http.client,"HTTPConnection",return_value=conn) as factory:
            for token,key in (("owner-token","anon-key"),("anon-key","anon-key"),("service-key","service-key")):
                result=s.gateway_request("service-key","anon-key","GET","/object/authenticated/bench-protected/file",token)
                self.assertEqual(result[:2],(200,b"payload"))
                factory.assert_called_with("127.0.0.1",18080,timeout=5)
                args,kwargs=conn.request.call_args
                self.assertEqual(args,("GET","/storage/v1/object/authenticated/bench-protected/file"))
                self.assertEqual(kwargs["headers"]["apikey"],key)
                self.assertEqual(kwargs["headers"]["Authorization"],"Bearer "+token)
            with self.assertRaises(ValueError):
                s.gateway_request("service-key","anon-key","GET","//external.invalid", "owner-token")
            with self.assertRaises(ValueError):
                s.gateway_request("service-key","anon-key","GET","/object/file","bad\r\nheader")
