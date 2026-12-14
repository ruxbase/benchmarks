import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import vps_envelope as v


class VPSResourceTests(unittest.TestCase):
    def test_fixed_unit_and_owner_only_plan(self):
        text=v.unit_text()
        self.assertIn("CPUQuota=500%",text)
        self.assertIn("MemoryMax=6442450944",text)
        self.assertIn("MemorySwapMax=0",text)
        self.assertNotIn("ExecStart",text)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"out"
            result=v.prepare(root,None,None)
            self.assertFalse(result["ranked_ready"])
            self.assertEqual(result["status"],"OPERATOR_PLAN_ONLY")
            self.assertEqual((root/v.e.SLICE).read_text(),text)
            with self.assertRaises(FileExistsError):
                v.prepare(root,None,None)

    def test_overlay_does_not_disclose_model_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            model=root/"model.json"
            model.write_text(json.dumps({"name":"rbbench-abcd","services":{
                "app":{"image":"local","environment":{"SECRET":"fake-secret"},"cpus":2},
                "postgres":{"image":"db","mem_limit":123}}}))
            result=v.prepare(root/"out","ruxbase",model)
            self.assertEqual(result["service_count"],2)
            raw=(root/"out/resource.override.yml").read_text()
            self.assertNotIn("fake-secret",raw)
            self.assertIn("cgroup_parent: rbbenchbudget.slice",raw)
            self.assertIn("cpus: !reset null",raw)

    def test_scope_and_budget_fail_closed(self):
        self.assertEqual(v.budget(),{"cpu_cores":5,"memory_bytes":6442450944,"memory_swap_max_bytes":0})
        with patch.object(v.e,"load_profile",return_value={"competitive_candidate":{
                "cpu_cores":3,"memory_bytes":6442450944,"memory_swap_max_bytes":0}}):
            with self.assertRaises(ValueError): v.budget()

    def test_hosted_and_unconfirmed_vps_capture_refused_before_inspection(self):
        with patch.dict(v.os.environ,{"GITHUB_ACTIONS":"true"},clear=True),patch.object(v,"live_host") as live:
            with self.assertRaises(ValueError): v.guard(True)
            live.assert_not_called()
        with patch.dict(v.os.environ,{},clear=True):
            with self.assertRaises(ValueError): v.guard(False)

    def snapshot(self):
        return {"status":v.p.STATUS,"kind":"ACTUAL_DOCKER_SHARED_ENVELOPE",
                "platform":"ruxbase","ranked_ready":False,"profile":v.budget(),
                "cpu_quota_cores":"5","memory_max_bytes":6442450944,"memory_swap_max_bytes":0,
                "unassigned_processes":0,"stable_snapshot":True,"service_count":2,
                "effective_cpu_count":8,"no_stricter_cpu_memory_limits_observed":True,
                "process_count":4,"services":{"app":{"pid":12},"postgres":{"pid":13}}}

    def test_snapshot_rejects_hosted_budget_and_missing_service(self):
        row=self.snapshot()
        v.validate_snapshot("ruxbase",row)
        for changed in (dict(row,cpu_quota_cores="3"),dict(row,profile=v.p.PROFILE),
                        dict(row,service_count=1),dict(row,unassigned_processes=1),
                        dict(row,stable_snapshot=False),dict(row,ranked_ready=True)):
            with self.assertRaises(ValueError): v.validate_snapshot("ruxbase",changed)

    def test_pre_post_rejects_host_session_and_generation_drift(self):
        before={"kind":"VPS_RESOURCE_OBSERVATION","status":v.STATUS,"ranked_ready":False,
                "phase":"before","platform":"ruxbase","observed_unix":100,
                "session":{"source_commit":"a"*40,"nonce":"b"*32},"snapshot":self.snapshot()}
        after=copy.deepcopy(before)
        after.update(phase="after",observed_unix=110)
        after["snapshot"]["process_count"]=5
        self.assertEqual(v.compare(before,after)["status"],"VPS_RESOURCE_CONTINUITY_REVIEW_REQUIRED")
        for field,value in (("phase","before"),("observed_unix",99),("session",{})):
            with self.assertRaises(ValueError): v.compare(before,dict(after,**{field:value}))
        after["snapshot"]["services"]["app"]["pid"]=99
        with self.assertRaises(ValueError): v.compare(before,after)
