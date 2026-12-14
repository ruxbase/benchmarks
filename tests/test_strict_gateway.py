import copy
import unittest
from unittest.mock import patch

import dataset
import strict_gateway as g
import crud_records as c


class GatewayPolicyTests(unittest.TestCase):
    def run_probe(self, fault=None):
        posts=list(dataset.rows("posts",200,42))
        a,b,peer=posts[0],posts[1],posts[100]
        rows={r["id"]:dict(r) for r in (a,b,peer)}
        calls=[]
        def api(method,path,key,token=None,body=None,prefer=None):
            self.assertEqual(key,"anon")
            self.assertTrue(path.startswith("/rest/v1/bench_posts?"))
            ident=path.split("id=eq.",1)[1].split("&",1)[0]
            row=rows[ident]
            calls.append((method,token,body))
            visible=token in (("owner","peer") if row["tenant_id"]==a["tenant_id"] else ("foreign",))
            if method=="GET":
                return 200,[dict(row)] if visible else []
            self.assertEqual(method,"PATCH")
            permitted=token=="owner" and ident==a["id"] and set(body)=={"title"}
            if permitted:
                row.update(body)
                return 200,[dict(row)]
            if fault=="persisted_denial" and token=="peer":
                row.update(body)
            if fault=="false_success" and token=="peer":
                return 200,[dict(row)]
            if fault=="server_error" and token=="peer":
                return 500,None
            return (403,None) if token=="owner" else (200,[])
        evidence={}
        def snapshot():
            return [dict(rows[x["id"]]) for x in (a,b,peer)]
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            if fault:
                with self.assertRaises(ValueError):
                    g.run(api,snapshot,a,b,peer,["owner","peer","foreign"],"anon",evidence)
                self.assertEqual(evidence["status"],"INCOMPLETE")
            else:
                g.run(api,snapshot,a,b,peer,["owner","peer","foreign"],"anon",evidence)
                self.assertEqual(evidence["status"],"DIAGNOSTIC_PASS")
                self.assertEqual(evidence["denied_mutations"],8)
                self.assertEqual(evidence["immutable_denials"],4)
                self.assertEqual(evidence["independent_snapshots"],11)
                self.assertEqual(evidence["restored"],True)
                self.assertEqual(snapshot(),[a,b,peer])
                self.assertFalse(evidence["ranked_ready"])
        return evidence

    def test_strict_gateway_policy(self):
        self.run_probe()

    def test_denied_response_does_not_prove_no_mutation(self):
        self.run_probe("persisted_denial")

    def test_success_or_server_error_is_not_denial(self):
        for fault in ("false_success","server_error"):
            self.run_probe(fault)

    def test_gateway_crud_route_is_explicit(self):
        self.assertEqual(c.base_path("supabase",gateway=True),"/rest/v1/bench_crud")
        self.assertEqual(c.base_path("supabase"),"/bench_crud")
        with self.assertRaises(ValueError):
            c.base_path("ruxbase",gateway=True)

    def test_refuse_non_hosted_execution(self):
        with patch.dict("os.environ",{},clear=True):
            with self.assertRaises(ValueError):
                g.run(None,None,None,None,None,[],None,{})
