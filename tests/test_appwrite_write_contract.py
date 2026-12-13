import unittest
from unittest.mock import patch
import appwrite_write_contract as c


class WriteContractTests(unittest.TestCase):
    def test_exact_mutability_and_rejection(self):
        original={"data":{"title":"a"},"permissions":["read"]}
        proposed={"data":{"title":"b"},"permissions":["read"]}
        self.assertEqual(c.classify(200,original,proposed,proposed),"MUTABLE")
        self.assertEqual(c.classify(403,original,original,proposed),"REJECTED_UNCHANGED")
        for status,after in ((200,original),(403,proposed),(500,original),(200,{"data":{},"permissions":[]})):
            with self.subTest(status=status),self.assertRaises(ValueError):
                c.classify(status,original,after,proposed)

    def test_refuse_outside_ci_before_network(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false","RUNNER_ENVIRONMENT":"self-hosted"}):
            with self.assertRaises(ValueError):
                c.probe(None,None,None,None,None,None,None)
