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

    def test_crud_round_contract_matches_actual_producer(self):
        import copy
        checks=[{"kind":k,"status":"PASS"} for k,n in
                (("forbidden_create",4),("owner_create",1),("authorized_read",2),
                 ("forbidden_read",2),("forbidden_delete",3),("owner_delete",1))
                for _ in range(n)]
        for platform in ("ruxbase","supabase","trailbase"):
            receipt={"kind":"REPEATED_CREATE_READ_DELETE_DIAGNOSTIC","platform":platform,
                     "status":"DIAGNOSTIC_PASS","ranked_ready":False,"cleanup":"PASS",
                     "cap_seconds":120,"elapsed_seconds":1.0,"completed_rounds":4,
                     "rounds":[{"round":i+1,"status":"DIAGNOSTIC_PASS","platform":platform,
                                "kind":"ORDINARY_CREATE_READ_DELETE_DIAGNOSTIC","ranked_ready":False,
                                "created":1,"read_verified":2,"deleted":1,"create_denied":4,
                                "read_denied":2,"delete_denied":3,"cleanup":"PASS","checks":checks,
                                "synthetic_record_id":"x%014x"%i} for i in range(4)]}
            self.assertEqual(p.crud_summary(receipt,platform),{"state":"DIAGNOSTIC_PASS","rounds":4})
            for field,value in (("status","PASS"),("cleanup","FAIL"),("created",True),
                                ("delete_denied",2),("synthetic_record_id","x00000000000000")):
                bad=copy.deepcopy(receipt)
                bad["rounds"][1][field]=value
                with self.subTest(platform=platform,field=field),self.assertRaises(ValueError):
                    p.crud_summary(bad,platform)
            bad=copy.deepcopy(receipt)
            bad["rounds"][1]["checks"]=bad["rounds"][1]["checks"][:-1]
            with self.assertRaises(ValueError):
                p.crud_summary(bad,platform)

    def test_partial_csv_retains_stage_status_but_not_admission(self):
        import csv
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{"GITHUB_SHA":"a"*40,
                "GITHUB_RUN_ID":"123","GITHUB_RUN_ATTEMPT":"1",
                "JOB_RESULTS":json.dumps({k:{"result":"success"} for k in p.SOURCES})}):
            root=Path(tmp)
            folder=root/"phase02-ruxbase";folder.mkdir()
            stages={k:{"state":"DIAGNOSTIC_PASS"} for k in p.SCENARIOS}
            stages["B01"]["state"]="INCOMPLETE"
            stages["B06"]["state"]="NOT_MEASURED_NATIVE_STACK"
            e={"schema":1,"platform":"ruxbase","identity":p.identity(),"job_status":"success",
               "ranked_ready":False,"input_sha256":{k:"f"*64 for k in p.KEYS["ruxbase"]},"scenarios":stages}
            path=folder/"phase02-ruxbase.json"
            path.write_text(json.dumps(e))
            self.assertEqual(p.combine(root,root/"partial"),1)
            with (root/"partial/coverage.csv").open() as f:
                rows=list(csv.DictReader(f))
            by={x["scenario"]:x for x in rows if x["platform"]=="ruxbase"}
            self.assertEqual((by["B02"]["state"],by["B02"]["admission"]),("DIAGNOSTIC_PASS","PARTIAL"))
            self.assertEqual((by["B01"]["state"],by["B01"]["admission"]),("INCOMPLETE","PARTIAL"))
            e["identity"]["run_attempt"]="2"
            path.write_text(json.dumps(e))
            self.assertEqual(p.combine(root,root/"stale-partial"),1)
            with (root/"stale-partial/coverage.csv").open() as f:
                rows=list(csv.DictReader(f))
            self.assertTrue(all(x["state"]=="INCOMPLETE" and x["admission"]=="REJECTED"
                                for x in rows if x["platform"]=="ruxbase"))
