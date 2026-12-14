import copy
import unittest
from unittest.mock import patch
import platform_envelope as p


class PlatformEnvelopeTests(unittest.TestCase):
    def model(self):
        return {"name":"rbbench-abcdefabcdef","services":{
            "app":{"image":"app:v1","cpus":2,"mem_limit":1024,"environment":{"X":"private"},
                   "deploy":{"resources":{"limits":{"cpus":"2","memory":"1g","pids":40},
                                          "reservations":{"memory":"128m"}}}},
            "postgres":{"image":"db:v1","cpuset":"0-1","ports":[]}}}

    def test_only_hard_limits_replaced(self):
        original=self.model()
        before=copy.deepcopy(original)
        result=p.transform(original,"ruxbase")
        self.assertEqual(original,before)
        self.assertEqual(result["services"]["app"]["deploy"]["resources"]["limits"],{"pids":40})
        self.assertEqual(result["services"]["app"]["environment"],{"X":"private"})
        self.assertEqual(result["services"]["app"]["cgroup_parent"],p.PARENT)
        self.assertNotIn("cpuset",result["services"]["postgres"])
        p.verify_model(original,result,"ruxbase")

    def test_reject_non_resource_changes(self):
        original=self.model()
        for change in ("image","environment","ports"):
            with self.subTest(change=change):
                actual=p.transform(original,"ruxbase")
                actual["services"]["app"][change]="changed"
                with self.assertRaises(ValueError):
                    p.verify_model(original,actual,"ruxbase")

    def test_overlay_resets_only_present_keys(self):
        text=p.overlay(self.model(),"ruxbase")
        self.assertIn("cpus: !reset null",text)
        self.assertIn("memory: !reset null",text)
        self.assertIn("cgroup_parent: rbbenchbudget.slice",text)
        self.assertNotIn("pids:",text)
        self.assertNotIn("environment:",text)
        self.assertNotIn("private",text)

    def test_scope_and_existing_parent(self):
        model=self.model()
        model["services"]["app"]["cgroup_parent"]="other.slice"
        with self.assertRaises(ValueError):
            p.transform(model,"ruxbase")
        with self.assertRaises(ValueError):
            p.transform(self.model(),"supabase")

    def test_continuity_allows_transient_process_counts_only(self):
        receipt={"status":p.STATUS,"platform":"ruxbase","profile":p.PROFILE,
                 "services":{"app":{"pid":42,"start_ticks":1,"container_id":"a"*64}},
                 "process_count":4,"ranked_ready":False}
        second=copy.deepcopy(receipt)
        second["process_count"]=5
        p.check_continuity(receipt,second)
        second["services"]["app"]["start_ticks"]=2
        with self.assertRaises(ValueError):
            p.check_continuity(receipt,second)
