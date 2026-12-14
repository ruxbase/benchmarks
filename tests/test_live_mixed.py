import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import dataset
import live_mixed as m
import read_bench as r


class LiveMixedTests(unittest.TestCase):
    def fixture(self,root):
        with patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":m.POSTS}}):
            return dataset.generate(root/"fixture")

    def test_exact_contract_and_disjoint_rows(self):
        for platform in r.MIXED_RESPONSE:
            p=r.extend_plan(r.plan(platform,"http://127.0.0.1:18090",
                {"profile":"small","post_count":m.POSTS,"seed":42},0,m.RATE,m.SECONDS),"mixed")
            self.assertEqual(len(p["writes"]),20)
            self.assertEqual(len(p["reads"]),20)
            self.assertFalse({w["expected"]["id"] for w in p["writes"]}&{x["expected"]["id"] for x in p["reads"]})

    def test_direct_rest_mixed_explicit_ci_only(self):
        manifest={"profile":"small","post_count":m.POSTS,"seed":42}
        def plan():
            return r.extend_plan(r.plan("supabase","http://127.0.0.1:18300",manifest,0,10,10),"mixed")
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            with self.assertRaises(ValueError):
                r.direct_rest_plan(plan())
            p=r.direct_rest_plan(plan(),allow_ci_mixed=True)
            self.assertTrue(p["ci_direct_mixed"])
            self.assertTrue(all(x["path"].startswith("/bench_posts?") for x in
                                [*p["records"],p["foreign"],*p["writes"],*p["reads"]]))
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false"}):
            with self.assertRaises(ValueError):
                r.direct_rest_plan(plan(),allow_ci_mixed=True)

    def test_repetition_and_independent_scan_fail_stop(self):
        for fail in (None,"measurement","scan"):
            with self.subTest(fail=fail),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                manifest=self.fixture(root)
                e={}
                scans=[m.POSTS,m.POSTS,0 if fail=="scan" else m.POSTS,m.POSTS]
                measurements=[{"measured_reads":80,"measured_updates":20},
                              ValueError("bad evidence") if fail=="measurement" else {"measured_reads":81,"measured_updates":20},
                              {"measured_reads":80,"measured_updates":20}]
                with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}), \
                     patch.object(r,"run",return_value=0) as child,patch.object(m,"inspect",side_effect=measurements), \
                     patch("live_mixed.time.monotonic",return_value=10):
                    call=lambda:m.run("ruxbase","http://127.0.0.1:18090",root/"fixture",manifest,"ordinary",
                                      root/"out",e,lambda:scans.pop(0))
                    if fail:
                        with self.assertRaises(ValueError):
                            call()
                        self.assertEqual(e["status"],"INCOMPLETE")
                        self.assertEqual([c["status"] for c in e["rounds"]],["PASS","INCOMPLETE","NOT_RUN"])
                        self.assertEqual(child.call_count,2)
                    else:
                        call()
                        self.assertEqual(e["status"],"DIAGNOSTIC_PASS")
                        self.assertEqual((e["measured_reads"],e["measured_updates"]),(241,60))
                        self.assertEqual(child.call_count,3)

    def test_trailbase_uses_one_mixed_driver_and_legacy_receipt_alias(self):
        # Regression for the duplicate legacy call using the public 10k
        # profile and colliding with the repeated campaign's output directory.
        import ast
        path=Path(__file__).resolve().parent/"live_trailbase.py"
        tree=ast.parse(path.read_text())
        calls=[node for node in ast.walk(tree) if isinstance(node,ast.Call)
               and isinstance(node.func,ast.Attribute) and isinstance(node.func.value,ast.Name)
               and node.func.attr=="run"]
        self.assertEqual(sum(c.func.value.id=="live_mixed" for c in calls),1)
        self.assertEqual(sum(c.func.value.id=="read_bench" for c in calls),0)

    def test_gateway_mixed_plan_is_bounded_and_explicit(self):
        manifest={"profile":"small","post_count":4000,"seed":42}
        def plan(origin="http://127.0.0.1:18080",platform="supabase"):
            return r.extend_plan(r.plan(platform,origin,manifest,0,10,10),"mixed")
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            p=r.gateway_mixed_plan(plan(),manifest)
            self.assertEqual(p["topology"],"official_envoy_gateway")
            self.assertTrue(p["ci_gateway_mixed"])
            self.assertTrue(all(x["path"].startswith("/rest/v1/") for x in
                                [*p["records"],p["foreign"],*p["writes"],*p["reads"]]))
            for bad in (plan("http://127.0.0.1:18300"),plan(platform="ruxbase"),
                        r.direct_rest_plan(plan(),allow_ci_mixed=True)):
                with self.assertRaises(ValueError): r.gateway_mixed_plan(bad,manifest)
            with self.assertRaises(ValueError):
                r.gateway_mixed_plan(plan(),dict(manifest,post_count=10000))
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false"}):
            with self.assertRaises(ValueError): r.gateway_mixed_plan(plan(),manifest)

    def test_gateway_receipt_is_not_direct_rest_or_unmarked_native(self):
        import json
        import report
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"receipt.json"
            row={"kind":"MIXED_DIAGNOSTIC","mode":"mixed","platform":"supabase","ranked_ready":False,
                 "rate":10,"seconds":10,"repeat":1,"tenant":0,"owner":0,"write_percent":20,
                 "fixture":{"profile":"small","post_count":4000,"seed":42},
                 "write_response_contract":"full_record","topology":"official_envoy_gateway",
                 "ci_gateway_mixed":True,"status":"INCOMPLETE","trials":[]}
            path.write_text(json.dumps(row))
            group,_=report.extract(path)
            self.assertEqual(group["topology"],"official_envoy_gateway")
            for changed in (dict(row,ci_gateway_mixed=False),dict(row,topology="native_api"),
                            dict(row,ci_direct_mixed=True),dict(row,rate=100)):
                path.write_text(json.dumps(changed))
                with self.assertRaises(ValueError): report.extract(path)

    def test_gateway_runner_uses_only_gateway_route_and_stops_on_bad_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); manifest=self.fixture(root); e={}
            scans=[4000,4000,0]
            measurement={"measured_reads":80,"measured_updates":20}
            with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}), \
                 patch.object(r,"run",return_value=0) as child,patch.object(m,"inspect",return_value=measurement) as inspect, \
                 patch("live_mixed.time.monotonic",return_value=10):
                with self.assertRaises(ValueError):
                    m.run("supabase","http://127.0.0.1:18080",root/"fixture",manifest,"owner",
                          root/"out",e,lambda:scans.pop(0),anon_key="anon",gateway=True)
            self.assertEqual(e["topology"],"official_envoy_gateway")
            self.assertEqual(e["status"],"INCOMPLETE")
            self.assertEqual(child.call_count,2)
            for call in child.call_args_list:
                self.assertIs(call.kwargs["direct_rest"],False)
                self.assertIs(call.kwargs["ci_direct_mixed"],False)
                self.assertIs(call.kwargs["ci_gateway_mixed"],True)
            self.assertTrue(inspect.call_args.kwargs["gateway"])

    def test_mixed_latency_cohorts_are_distinct(self):
        self.assertEqual(m.latency_cohort("ruxbase"),m.latency_cohort("supabase"))
        self.assertNotEqual(m.latency_cohort("trailbase"),m.latency_cohort("supabase"))
        with self.assertRaises(ValueError): m.latency_cohort("appwrite")
