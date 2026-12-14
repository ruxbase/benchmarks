import copy
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import campaign_trial as c

class CampaignTrialTests(unittest.TestCase):
    def args(self,platform="ruxbase",mode="read",mutations=False):
        return SimpleNamespace(platform=platform,mode=mode,allow_mutations=mutations,
            local="10.1.2.4",peer="10.1.2.3",port=18090,trial_id="a"*32,
            sut="sut.json",generator="generator.json",target_receipt="target.json",
            probe_receipt="probe.json",key_file="key",dataset="medium",credentials="creds.json",
            confirm_disposable=True,confirm_trusted_private_network=True,hosted=False)

    def test_adapter_map_and_exclusions(self):
        for platform in c.plan.PLATFORMS:
            for mode in ("read","query","auth","storage-lifecycle"):
                a=self.args(platform,mode,mode=="storage-lifecycle")
                args,relative=c.command(a,Path("/private/trial"))
                self.assertIn("--trial-id",args)
                self.assertIn(a.trial_id,args)
                self.assertEqual(Path(args[1]).name,"remote_transport.py" if mode in ("read","query") else "remote_features.py")
                self.assertNotIn("--rate",args)
                self.assertEqual(relative,"workload/receipt.json" if mode in ("read","query") else "feature.json")
        for mode in ("mixed","realtime"):
            with self.assertRaises(ValueError): c.command(self.args("appwrite",mode,True),Path("/private/trial"))
            with self.assertRaises(ValueError): c.command(self.args("ruxbase",mode),Path("/private/trial"))
        with self.assertRaises(ValueError): c.command(self.args(mode="storage-lifecycle"),Path("/private/trial"))

    def test_environment_ordinary_allowlist(self):
        supplied={"PATH":"/bin","BENCH_USER_TOKEN":"ordinary","BENCH_SUPABASE_ANON_KEY":"anon",
                  "BENCH_APPWRITE_PROJECT":"project","BENCH_ADMIN_PASSWORD":"secret","HTTP_PROXY":"proxy",
                  "OPENAI_API_KEY":"secret","PYTHONPATH":"bad"}
        env=c.environment(self.args("supabase"),supplied)
        self.assertEqual(env,{"PATH":"/bin","BENCH_USER_TOKEN":"ordinary","BENCH_SUPABASE_ANON_KEY":"anon"})
        self.assertEqual(c.environment(self.args(mode="auth"),supplied),{"PATH":"/bin"})

    def receipt(self,mode="read"):
        binding={"trial_id":"a"*32,"source_commit":"1"*40,"source_tree":"2"*40,
                 "host_receipt_sha256":{"sut":"3"*64,"generator":"4"*64},
                 "link_receipt_sha256":{"target":"5"*64,"generator":"6"*64}}
        journal={"kind":"CAMPAIGN_PRIVATE_TRIAL","status":"WORKLOAD_OBSERVED_REVIEW_REQUIRED",
                 "platform":"ruxbase","mode":mode,"ranked_ready":False,"competitive_admission":"HOLD",
                 "trial_id":"a"*32,"binding":binding,"fixture":{"example":"manifest"},
                 "workload_sha256":"7"*64,"elapsed_seconds":20,"exit_code":0}
        row={"kind":"PRIVATE_REMOTE_READ_DIAGNOSTIC","status":"DIAGNOSTIC_PASS","ranked_ready":False,
             "platform":"ruxbase","mode":mode,"fixture":journal["fixture"],"remote_transport":binding,
             "rate":10,"seconds":10,"repeat":1,"plan_sha256":"a"*64,"trials":[{"private_route_rechecked":True}]}
        return journal,row

    def test_receipt_binding_and_actual_rate(self):
        journal,row=self.receipt()
        c.validate_workload(journal,row)
        for patch_row in ({"platform":"supabase"},{"rate":100},{"status":"INCOMPLETE"},
                          {"ranked_ready":True},{"remote_transport":dict(row["remote_transport"],trial_id="b"*32)}):
            with self.assertRaises(ValueError): c.validate_workload(journal,dict(row,**patch_row))

    def test_no_success_when_child_has_no_receipt(self):
        a=self.args()
        with tempfile.TemporaryDirectory() as d,patch.object(c.v,"guard"), \
             patch.object(c.transport.Admission,"validate",return_value={"trial_id":a.trial_id}), \
             patch.object(c.fixture_admission,"fixture",return_value={}), \
             patch.object(c.runner,"run_process",return_value=("COMPLETED",0)):
            out=Path(d)/"trial"
            result=c.run(a,out)
            self.assertEqual(result["status"],"INVALID_EVIDENCE")
            self.assertFalse(result["ranked_ready"])
            self.assertEqual(json.loads((out/"campaign.json").read_text()),result)

    def test_mutation_timeout_preserves_discard_gate(self):
        a=self.args(mode="mixed",mutations=True)
        with tempfile.TemporaryDirectory() as d,patch.object(c.v,"guard"), \
             patch.object(c.transport.Admission,"validate",return_value={"trial_id":a.trial_id}), \
             patch.object(c.fixture_admission,"fixture",return_value={}), \
             patch.object(c.runner,"run_process",return_value=("TIMEOUT",None)):
            result=c.run(a,Path(d)/"trial")
            self.assertEqual(result["status"],"TIMEOUT")
            self.assertEqual(result["fixture_reuse"],"DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED")

    def test_reconcile_requires_same_hash_and_raw_resources(self):
        j,row=self.receipt()
        with patch.object(c.resources,"reconcile",return_value={"status":"REVIEW_REQUIRED","ranked_ready":False,
                "platform":"ruxbase","trial_id":"a"*32,"mode":"read"}) as align:
            result=c.reconcile(j,row,"7"*64,{},0,100,raw={},plan_hash="a"*64)
            self.assertEqual(result["status"],"CONTENT_MATCH_REVIEW_REQUIRED")
            self.assertFalse(result["ranked_ready"])
            align.assert_called_once()
            with self.assertRaises(ValueError): c.reconcile(j,row,"0"*64,{},0,100,raw={},plan_hash=None)
            with self.assertRaises(ValueError): c.reconcile(j,row,"7"*64,{},0,100,plan_hash=None)

    def test_mutation_requires_post_scan_and_storage_witness(self):
        for mode in ("mixed","realtime","storage-lifecycle"):
            with self.assertRaises(ValueError): c.require_extras(mode,None,None)
        with self.assertRaises(ValueError): c.require_extras("storage-lifecycle","scan",None)
        c.require_extras("storage-lifecycle","scan",{})
        with self.assertRaises(ValueError): c.require_extras("read","scan",None)

    def test_plan_hash_and_duplicate_output_guard(self):
        j,row=self.receipt()
        row["plan_sha256"]="a"*64
        with self.assertRaises(ValueError):
            c.reconcile(j,row,"7"*64,{},0,100,raw={},plan_hash="b"*64)
        with tempfile.TemporaryDirectory() as d,patch.object(c.v,"guard"),patch.object(c.runner,"run_process") as child:
            with self.assertRaises(FileExistsError): c.run(self.args(),Path(d))
            child.assert_not_called()

    def test_inherited_deadline_refuses_launch_after_preflight(self):
        import time
        a=self.args()
        with tempfile.TemporaryDirectory() as d,patch.object(c.v,"guard"), \
             patch.object(c.transport.Admission,"validate",return_value={"trial_id":a.trial_id}), \
             patch.object(c.fixture_admission,"fixture",return_value={}), \
             patch.object(c.runner,"run_process") as child:
            result=c.run(a,Path(d)/"trial",absolute_deadline=time.monotonic()-1)
            child.assert_not_called()
            self.assertEqual(result["status"],"TIMEOUT")

    def test_child_inherits_earliest_deadline(self):
        import time
        a=self.args()
        limit=time.monotonic()+30
        with tempfile.TemporaryDirectory() as d,patch.object(c.v,"guard"), \
             patch.object(c.transport.Admission,"validate",return_value={"trial_id":a.trial_id}), \
             patch.object(c.fixture_admission,"fixture",return_value={}), \
             patch.object(c.runner,"run_process",return_value=("TIMEOUT",None)) as child:
            result=c.run(a,Path(d)/"trial",absolute_deadline=limit)
            self.assertEqual(child.call_args.args[1],limit)
            self.assertEqual(result["status"],"TIMEOUT")
