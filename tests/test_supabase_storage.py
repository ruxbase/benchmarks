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
