import unittest
from unittest.mock import patch

import appwrite_storage as s


class AppwriteStorageTests(unittest.TestCase):
    def test_canonical_bytes_and_multipart(self):
        data=s.multipart("f"+"0"*14,['read("user:u00000000000000")'],"0"*32)
        self.assertEqual(len(s.DATA),65536)
        self.assertEqual(data.count(s.DATA),1)
        self.assertIn(b'name="permissions[]"\r\n\r\nread("user:u00000000000000")',data)
        self.assertTrue(data.endswith(b"--"+b"0"*32+b"--\r\n"))
        for fid,acl,boundary in (("bad",[],"0"*32),("f"+"0"*14,["bad\r\n"],"0"*32),
                                 ("f"+"0"*14,[],"bad")):
            with self.assertRaises(ValueError):
                s.multipart(fid,acl,boundary)

    def test_refuse_non_hosted_before_network(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false","RUNNER_ENVIRONMENT":"self-hosted"}):
            with self.assertRaises(ValueError):
                s.probe(None,None,None,None,None,{})
