import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import read_bench as r
import report
import stress


class GatewayLadderTests(unittest.TestCase):
    manifest={"profile":"small","post_count":4000,"seed":42}

    def plan(self,rate=500,origin="http://127.0.0.1:18080",platform="supabase"):
        return r.extend_plan(r.plan(platform,origin,self.manifest,0,rate,10),"read")

    def test_gateway_plan_requires_exact_hosted_scope(self):
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            plan=r.gateway_read_plan(self.plan(),self.manifest)
            self.assertEqual(plan["topology"],"official_envoy_gateway")
            self.assertIs(plan["ci_gateway_read"],True)
            for bad in (self.plan(1000),self.plan(origin="http://127.0.0.1:18300"),self.plan(platform="ruxbase")):
                with self.assertRaises(ValueError): r.gateway_read_plan(bad,self.manifest)
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false"}):
            with self.assertRaises(ValueError): r.gateway_read_plan(self.plan(),self.manifest)

    def test_gateway_receipt_requires_marker(self):
        row={"kind":"POINT_READ_DIAGNOSTIC","mode":"read","platform":"supabase","ranked_ready":False,
             "rate":500,"seconds":10,"repeat":1,"tenant":0,"fixture":self.manifest,
             "topology":"official_envoy_gateway","ci_gateway_read":True,
             "arrival_scheduler":r.ARRIVAL_SCHEDULER,"status":"INCOMPLETE","trials":[]}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"receipt.json"
            path.write_text(json.dumps(row))
            group,_=report.extract(path)
            self.assertEqual(group["topology"],"official_envoy_gateway")
            for bad in (dict(row,ci_gateway_read=False),dict(row,topology="native_api"),
                        dict(row,rate=1000),dict(row,ci_gateway_mixed=True)):
                path.write_text(json.dumps(bad))
                with self.assertRaises(ValueError): report.extract(path)

    def test_gateway_ladder_never_accepts_implicit_cli_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                stress.run("supabase","http://127.0.0.1:18080",tmp,Path(tmp)/"out",
                           confirmed=True,topology="official_envoy_gateway")
