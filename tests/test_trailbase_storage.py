import base64
import unittest
import trailbase_storage as s


class TrailBaseStorageTests(unittest.TestCase):
    def test_fixture_and_native_policy(self):
        user={"id":"u"+"0"*14,"tenant_id":"t"+"0"*14}
        want=s.payload(user,"f"+"0"*14)
        self.assertEqual(base64.urlsafe_b64decode(want["payload"]["data"]),s.DATA)
        self.assertEqual(len(s.DATA),65536)
        config=s.config_entry()
        self.assertIn("acl_authenticated: [CREATE, READ, DELETE]",config)
        self.assertIn("_REQ_.author_id",config)
        self.assertIn("_ROW_.author_id",config)
        self.assertNotIn("acl_world",config)
        self.assertNotIn("UPDATE",config)
        self.assertIn("jsonschema('std.FileUpload', payload)",s.SCHEMA)
        with self.assertRaises(ValueError):
            s.payload(user,"../bad")

    def test_nonloopback_target_refused(self):
        with self.assertRaises(ValueError):
            s.request(1234,"GET",s.PATH)
