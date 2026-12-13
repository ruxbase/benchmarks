import unittest
import appwrite_create_contract as c


class AppwriteCreateContractTests(unittest.TestCase):
    def test_classify_exact_persistence(self):
        want={"id":"x00000000000000","tenant_id":"t00000000000001","author_id":"u00000000000002","title":"synthetic","body":"body"}
        acl=['read("user:u00000000000000")','delete("user:u00000000000000")']
        got=dict({k:v for k,v in want.items() if k!="id"},**{"$id":want["id"],"$permissions":acl})
        self.assertEqual(c.classify(201,got,want,acl),"ACCEPTED_PERSISTED")
        self.assertEqual(c.classify(403,None,want,acl),"REJECTED_ABSENT")
        for status,row in ((403,got),(201,None),(201,dict(got,tenant_id="wrong")),(201,dict(got,**{"$permissions":[]}))):
            with self.assertRaises(ValueError):
                c.classify(status,row,want,acl)
