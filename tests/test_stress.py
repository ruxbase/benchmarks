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
            return ("COMPLETED",0) if ok else ("FAIL",1)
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

    def test_cli_failure_code_is_distinct_from_k6_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            args=["--rate","100","--out",str(root/"trial")]
            state,code=self.fake("drop")(args,0,None)
            path=root/"trial/receipt.json"
            actual,_=stress.inspect(path,"ruxbase",self.manifest,0,100,state,code)
            self.assertEqual(actual,"DROPPED_OFFERS")
            with self.assertRaises(ValueError):
                stress.inspect(path,"ruxbase",self.manifest,0,100,state,99)

    def test_stage_runner_and_topology_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            def stage(rate,folder,deadline):
                return self.fake()(["--rate",str(rate),"--out",str(folder)],deadline,None)
            with patch.object(stress.dataset,"verify",return_value=self.manifest):
                result=stress.run("ruxbase","http://127.0.0.1:18090",tmp,Path(tmp)/"out",confirmed=True,stage_runner=stage)
                self.assertEqual(result["highest_passing_tested_rate"],500)
                self.assertEqual(result["topology"],"native_api")
                with self.assertRaises(ValueError):
                    stress.run("ruxbase","http://127.0.0.1:18090",tmp,Path(tmp)/"bad",confirmed=True,stage_runner=stage,topology="direct_rest")

    def test_classified_invalid_never_becomes_capacity_pass(self):
        import read_bench
        for kind,expected in (("semantic_mismatch","SEMANTIC_FAILURE"),
                              ("transport_timeout","HTTP_OR_TRANSPORT_FAILURE"),
                              ("http_5xx","HTTP_OR_TRANSPORT_FAILURE")):
            with self.subTest(kind=kind),tempfile.TemporaryDirectory() as tmp:
                def child(args,deadline,output):
                    state,code=self.fake("invalid")(args,deadline,output)
                    folder=Path(args[args.index("--out")+1])
                    summary=folder/"trial-1.json"
                    raw=json.loads(summary.read_text())
                    counts=dict.fromkeys(read_bench.FAILURE_KEYS,0)
                    counts[kind]=raw["invalid"]
                    raw["failure_counts"]=counts
                    summary.write_text(json.dumps(raw))
                    path=folder/"receipt.json"
                    receipt=json.loads(path.read_text())
                    receipt["trials"][0]["failure_counts"]=counts
                    path.write_text(json.dumps(receipt))
                    return state,code
                with patch.object(stress.dataset,"verify",return_value=self.manifest),patch.object(stress.campaign,"child",side_effect=child):
                    result=stress.run("ruxbase","http://127.0.0.1:18090",tmp,Path(tmp)/"out",confirmed=True)
                self.assertEqual(result["status"],"INCOMPLETE")
                self.assertEqual([x["state"] for x in result["steps"]],["STEP_PASS",expected,"NOT_RUN"])
                self.assertEqual(result["steps"][1]["measurement"]["failure_counts"][kind],1)
                self.assertEqual(result["highest_passing_tested_rate"],10)

    def test_invalid_stage_retains_bounded_failure_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            def child(args,deadline,output):
                state,code=self.fake()(args,deadline,output)
                folder=Path(args[args.index("--out")+1])
                path=folder/"receipt.json"
                raw=json.loads(path.read_text())
                raw["status"]="FAIL"
                raw["trials"][0].update(status="INVALID_EVIDENCE",exit_code=99,
                    failure_stage="SUMMARY_VALIDATION",failure_class="ValueError",private="do not emit")
                path.write_text(json.dumps(raw))
                return "FAIL",1
            with patch.object(stress.dataset,"verify",return_value=self.manifest),patch.object(stress.campaign,"child",side_effect=child):
                result=stress.run("ruxbase","http://127.0.0.1:18090",tmp,Path(tmp)/"out",confirmed=True)
            self.assertEqual(result["status"],"INCOMPLETE")
            step=result["steps"][0]
            self.assertEqual(step["state"],"INVALID_EVIDENCE")
            self.assertEqual(step["failure_evidence"]["trial_failure_stage"],"SUMMARY_VALIDATION")
            self.assertEqual(step["failure_evidence"]["k6_exit_code"],99)
            self.assertNotIn("do not emit",json.dumps(result))
            self.assertEqual(result["steps"][1]["state"],"NOT_RUN")
