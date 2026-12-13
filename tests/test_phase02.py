import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import phase02 as p


class Phase02Tests(unittest.TestCase):
    def test_missing_inputs_never_pass(self):
        for platform in p.SOURCES:
            self.assertTrue(all(x["state"] in ("INCOMPLETE","NOT_MEASURED_NATIVE_STACK")
                                for x in p.summary(platform,{}).values()))

    def test_resource_evidence_requires_all_three_windows(self):
        a={"status":"DIAGNOSTIC_PASS","ranked_ready":False,"resources_requested":True,
           "stages":[{"name":k,"state":"DIAGNOSTIC_PASS","resource_status":"DIAGNOSTIC_CAPTURED",
                      "resources":{"samples_in_window":2}} for k in ("read","query","mixed")]}
        self.assertEqual(p.summary("resources",{"live":a})["B06"]["state"],"ENGINE_DIAGNOSTIC_ONLY")
        a["stages"][1]["resources"]["samples_in_window"]=1
        self.assertEqual(p.summary("resources",{"live":a})["B06"]["state"],"INCOMPLETE")

    def test_combiner_rejects_missing_stale_or_failed_job(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{"GITHUB_SHA":"a"*40,
                "GITHUB_RUN_ID":"123","GITHUB_RUN_ATTEMPT":"1",
                "JOB_RESULTS":json.dumps({k:{"result":"success"} for k in p.SOURCES})}):
            root=Path(tmp)
            for platform in p.SOURCES:
                folder=root/("phase02-"+platform);folder.mkdir()
                stages={"B06":{"state":"ENGINE_DIAGNOSTIC_ONLY"}} if platform=="resources" else {
                    k:{"state":"NOT_MEASURED_NATIVE_STACK" if k=="B06" else "NOT_EQUIVALENT" if platform=="appwrite" and k in ("B01","B02") else "DIAGNOSTIC_PASS"} for k in p.SCENARIOS}
                e={"schema":1,"platform":platform,"identity":p.identity(),"job_status":"success",
                   "ranked_ready":False,"input_sha256":{k:"f"*64 for k in p.KEYS[platform]},"scenarios":stages}
                (folder/("phase02-"+platform+".json")).write_text(json.dumps(e))
            self.assertEqual(p.combine(root,root/"good"),0)
            path=root/"phase02-appwrite/phase02-appwrite.json"
            data=json.loads(path.read_text());data["identity"]["run_attempt"]="2"
            path.write_text(json.dumps(data))
            self.assertEqual(p.combine(root,root/"stale"),1)
            path.unlink()
            self.assertEqual(p.combine(root,root/"missing"),1)
            self.assertFalse(json.loads((root/"missing/report.json").read_text())["ranked_ready"])
