import json
import unittest
from unittest.mock import patch

import auth_load as a
import dataset


class AuthLoadTests(unittest.TestCase):
    def setUp(self):
        self.creds={dataset.record_id("u",i*2):{"email":f"bench{i*2:03d}@example.invalid","password":"synthetic-secret"}
                    for i in range(8)}
        self.manifest={"profile":"small","post_count":200,"seed":42}

    def success(self,*args):
        return {"platform":args[0],"status":"DIAGNOSTIC_PASS","ranked_ready":False,"login_ms":1,
                "token_ready_ms":2,"authorized_read_ms":3,"cross_tenant_denied":True,"anonymous_denied":True,
                "session_cleanup":"created session deleted"}

    def test_complete_waves_and_no_credentials(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(a.auth_probe,"probe",side_effect=self.success) as probe:
            receipt=a.run("ruxbase","http://127.0.0.1:18090",self.manifest,self.creds,{})
        self.assertEqual(probe.call_count,8)
        self.assertEqual({x.args[3] for x in probe.call_args_list},set(range(8)))
        self.assertEqual(receipt["passed"],8)
        self.assertEqual(receipt["latency_ms"]["login_ms"]["count"],8)
        self.assertNotIn("synthetic-secret",json.dumps(receipt))
        self.assertNotIn("example.invalid",json.dumps(receipt))

    def test_failure_preserved_and_next_wave_not_run(self):
        receipt={}
        def fail(*args):
            if args[3]==1:
                raise ValueError("synthetic-secret")
            return self.success(*args)
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(a.auth_probe,"probe",side_effect=fail):
            with self.assertRaises(ValueError):
                a.run("appwrite","http://127.0.0.1:18080",self.manifest,self.creds,receipt)
        self.assertEqual((receipt["passed"],receipt["failed"],receipt["not_run"]),(3,1,4))
        self.assertEqual(receipt["status"],"INCOMPLETE")
        self.assertNotIn("latency_ms",receipt)
        self.assertNotIn("synthetic-secret",json.dumps(receipt))

    def test_refuse_other_environment(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false","RUNNER_ENVIRONMENT":"self-hosted"}):
            with self.assertRaises(ValueError):
                a.run("ruxbase","http://127.0.0.1:18090",self.manifest,self.creds,{})
