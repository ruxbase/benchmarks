import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import stress


class StressTests(unittest.TestCase):
    def setUp(self):
        self.manifest={"profile":"small","seed":42,"post_count":200}

    def fake(self,stop=None):
        def child(args,deadline,output):
            rate=int(args[args.index("--rate")+1])
            folder=Path(args[args.index("--out")+1])
            folder.mkdir()
            plan=folder/"plan.json"
            plan.write_text("{}")
            total=rate*10
            dropped=1 if stop=="drop" and rate==100 else 0
            invalid=1 if stop=="invalid" and rate==100 else 0
            n=total-dropped-invalid
            p95=21 if stop=="slo" and rate==100 else 2
            raw={"valid":n,"invalid":invalid,"dropped":dropped,"within_slo":n,
                 "iterations":total-dropped,"latency_ms":{"count":n,"p(50)":1,"p(95)":p95,"p(99)":30}}
            (folder/"trial-1.json").write_text(json.dumps(raw))
            ok=not (invalid or dropped)
            receipt={"kind":"POINT_READ_DIAGNOSTIC","mode":"read","platform":"ruxbase","ranked_ready":False,
                     "rate":rate,"seconds":10,"tenant":0,"repeat":1,"fixture":self.manifest,"slo_ms":20,
                     "plan_sha256":hashlib.sha256(plan.read_bytes()).hexdigest(),
                     "status":"DIAGNOSTIC_PASS" if ok else "FAIL",
                     "trials":[{"trial":1,"status":"DIAGNOSTIC_PASS" if ok else "FAIL","exit_code":0 if ok else 99,
                                "counts":{k:v for k,v in raw.items() if k!="latency_ms"},"latency_ms":raw["latency_ms"]}]}
            (folder/"receipt.json").write_text(json.dumps(receipt))
            return ("COMPLETED",0) if ok else ("FAIL",99)
        return child

    def test_completed_and_first_limit(self):
        for stop,expected,states in (
            (None,"DIAGNOSTIC_PASS",["STEP_PASS"]*3),
            ("slo","LIMIT_OBSERVED",["STEP_PASS","SLO_NOT_MET","NOT_RUN"]),
            ("drop","LIMIT_OBSERVED",["STEP_PASS","DROPPED_OFFERS","NOT_RUN"]),
            ("invalid","INCOMPLETE",["STEP_PASS","SEMANTIC_OR_HTTP_FAILURE","NOT_RUN"])):
            with self.subTest(stop=stop),tempfile.TemporaryDirectory() as tmp:
                with patch.object(stress.dataset,"verify",return_value=self.manifest),patch.object(stress.campaign,"child",side_effect=self.fake(stop)):
                    result=stress.run("ruxbase","http://127.0.0.1:18090",tmp,Path(tmp)/"out",confirmed=True)
                self.assertEqual(result["status"],expected)
                self.assertEqual([x["state"] for x in result["steps"]],states)
                self.assertEqual(result["highest_passing_tested_rate"],500 if stop is None else 10)
                self.assertIsNone(result["saturation_rate"])

    def test_timeout_not_capacity(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(stress.dataset,"verify",return_value=self.manifest),patch.object(stress.campaign,"child",return_value=("TIMEOUT",None)):
                result=stress.run("ruxbase","http://127.0.0.1:18090",tmp,Path(tmp)/"out",confirmed=True)
            self.assertEqual(result["status"],"INCOMPLETE")
            self.assertEqual([x["state"] for x in result["steps"]],["TIMEOUT","NOT_RUN","NOT_RUN"])
