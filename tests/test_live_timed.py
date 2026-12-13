import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import dataset
import live_timed as l
import read_bench as r


class LiveTimedTests(unittest.TestCase):
    def test_direct_rest_isolated_to_ci_read_query(self):
        manifest={"profile":"small","post_count":200,"seed":42}
        for mode in ("read","query"):
            plan=r.extend_plan(r.plan("supabase","http://127.0.0.1:18300",manifest,0,10,10),mode)
            with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
                r.direct_rest_plan(plan)
            self.assertEqual(plan["topology"],"direct_rest")
            self.assertTrue(all(x["path"].startswith("/bench_posts?") for x in [*plan["records"],plan["foreign"],*plan.get("queries",[])]))
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false"}):
            with self.assertRaises(ValueError):
                r.direct_rest_plan(r.extend_plan(r.plan("supabase","http://127.0.0.1:18300",manifest,0,10,10),"read"))

    def test_fail_stop_preserves_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":200}}):
                manifest=dataset.generate(root/"fixture")
            evidence={}
            with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(r,"run",side_effect=ValueError("synthetic-secret")):
                with self.assertRaises(ValueError):
                    l.run("ruxbase","http://127.0.0.1:18090",root/"fixture",manifest,"ordinary",root/"out",evidence)
            self.assertEqual(evidence["status"],"INCOMPLETE")
            self.assertEqual([x["status"] for x in evidence["trials"]],["INCOMPLETE","NOT_RUN"])
            self.assertNotIn("synthetic-secret",(root/"out/live-timed.json").read_text())

    def test_ladder_limit_is_not_a_failure_or_rank(self):
        import hashlib
        import stress
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":200}}):
                manifest=dataset.generate(root/"fixture")
            def fake_run(platform,origin,fixture,tenant,rate,seconds,repeat,confirmed,mode="read",output=None,**kwargs):
                output.mkdir()
                plan=output/"plan.json"
                plan.write_text("{}")
                total=rate*seconds
                summary={"valid":total,"invalid":0,"dropped":0,"within_slo":total,"iterations":total,
                         "latency_ms":{"count":total,"p(50)":1,"p(95)":2,"p(99)":3}}
                (output/"trial-1.json").write_text(json.dumps(summary))
                receipt={"kind":"POINT_READ_DIAGNOSTIC" if mode=="read" else "QUERY_DIAGNOSTIC",
                         "mode":mode,"platform":platform,"topology":"native_api","ranked_ready":False,
                         "rate":rate,"seconds":seconds,"tenant":tenant,"repeat":repeat,"fixture":manifest,
                         "slo_ms":20 if mode=="read" else 50,"plan_sha256":hashlib.sha256(plan.read_bytes()).hexdigest(),
                         "status":"DIAGNOSTIC_PASS","trials":[{"trial":1,"status":"DIAGNOSTIC_PASS","exit_code":0,
                         "counts":{k:v for k,v in summary.items() if k!="latency_ms"},"latency_ms":summary["latency_ms"]}]}
                (output/"receipt.json").write_text(json.dumps(receipt))
                return 0
            limit={"status":"LIMIT_OBSERVED","ranked_ready":False,"highest_passing_tested_rate":10,"saturation_rate":None}
            with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(r,"run",side_effect=fake_run),patch.object(stress,"run",return_value=limit) as ladder:
                result=l.run("ruxbase","http://127.0.0.1:18090",root/"fixture",manifest,"ordinary",root/"out",{})
            self.assertEqual(result["status"],"DIAGNOSTIC_PASS")
            self.assertEqual(result["ladder"],limit)
            self.assertFalse(result["ranked_ready"])
            self.assertEqual(ladder.call_args.kwargs["topology"],"native_api")
            self.assertEqual(json.loads((root/"out/live-timed.json").read_text())["ladder"],limit)

    def failed_availability_ladder(self):
        import stress
        counts=dict.fromkeys(r.FAILURE_KEYS,0)
        counts.update(transport_timeout=1188,http_5xx=686)
        return {"status":"INCOMPLETE","ranked_ready":False,"highest_passing_tested_rate":100,
                "saturation_rate":None,"steps":[
                    {"rate":10,"seconds":stress.SECONDS,"state":"STEP_PASS"},
                    {"rate":100,"seconds":stress.SECONDS,"state":"STEP_PASS"},
                    {"rate":500,"seconds":stress.SECONDS,"state":"HTTP_OR_TRANSPORT_FAILURE",
                     "child_state":"FAIL","exit_code":1,
                     "measurement":{"valid":1680,"invalid":1874,"dropped":1447,"failure_counts":counts}}]}

    def test_availability_evidence_candidate_fail_closed(self):
        import copy
        ladder=self.failed_availability_ladder()
        self.assertTrue(l.availability_failure_candidate(ladder))
        for kind in ("semantic_mismatch","transport_other","http_429","http_other"):
            bad=copy.deepcopy(ladder)
            c=bad["steps"][2]["measurement"]["failure_counts"]
            c["transport_timeout"]-=1
            c[kind]+=1
            self.assertFalse(l.availability_failure_candidate(bad))
        for change in ("unknown","bad_sum","all_failed","no_lower_pass","deadline","bad_exit","wrong_rate"):
            bad=copy.deepcopy(ladder)
            if change=="unknown":
                bad["steps"][2]["measurement"].pop("failure_counts")
            elif change=="bad_sum":
                bad["steps"][2]["measurement"]["invalid"]+=1
            elif change=="all_failed":
                bad["steps"][2]["measurement"]["valid"]=0
            elif change=="no_lower_pass":
                bad["steps"][1]["state"]="TIMEOUT"
            elif change=="deadline":
                bad["steps"][2]["state"]="TIMEOUT"
            elif change=="bad_exit":
                bad["steps"][2]["exit_code"]=0
            else:
                bad["highest_passing_tested_rate"]=500
            self.assertFalse(l.availability_failure_candidate(bad),change)

    def test_post_limit_verification_preserves_failure_and_requires_fresh_pass(self):
        import copy
        import time
        import stress
        ladder=self.failed_availability_ladder()
        original=copy.deepcopy(ladder)
        zero=dict.fromkeys(r.FAILURE_KEYS,0)
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/"post-limit"
            for step,counts,accepted in (("STEP_PASS",zero,True),
                                         ("SLO_NOT_MET",zero,False),
                                         ("STEP_PASS",None,False),
                                         ("HTTP_OR_TRANSPORT_FAILURE",zero,False)):
                evidence={}
                with patch.object(stress,"inspect",return_value=(step,{"failure_counts":counts})):
                    stage=unittest.mock.Mock(return_value=("COMPLETED",0))
                    if accepted:
                        l.verify_after_availability_failure(ladder,stage,folder,"appwrite",{},"native_api",
                                                           time.monotonic()+60,evidence)
                        self.assertEqual(evidence["status"],"OBSERVED_AVAILABILITY_FAILURE")
                    else:
                        with self.assertRaises(ValueError):
                            l.verify_after_availability_failure(ladder,stage,folder,"appwrite",{},"native_api",
                                                               time.monotonic()+60,evidence)
                        self.assertEqual(evidence["status"],"INCOMPLETE")
                    self.assertEqual(stage.call_args.args[0],10)
            self.assertEqual(ladder,original)
            with self.assertRaises(ValueError):
                l.verify_after_availability_failure(ladder,lambda *a:self.fail("must not run"),folder,
                                                   "appwrite",{},"native_api",time.monotonic()+1,{})
