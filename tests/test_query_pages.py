import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit
import dataset
import query_pages as p


class PageTests(unittest.TestCase):
    def test_native_offset_contracts(self):
        for platform in ("ruxbase","supabase","appwrite","trailbase"):
            q=parse_qs(urlsplit(p.page_path(platform,0,3)).query)
            if platform=="ruxbase":
                self.assertEqual(q["page"],["4"])
                self.assertEqual(q["perPage"],["1"])
            elif platform=="appwrite":
                self.assertEqual(json.loads(q["queries[4]"][0]),{"method":"offset","values":[3]})
            else:
                self.assertEqual(q["offset"],["3"])
        with self.assertRaises(ValueError):
            p.page_path("ruxbase",0,-1)

    def test_exact_order_and_tenant(self):
        rows=list(dataset.rows("posts",200,42))
        self.assertTrue(p.matches("ruxbase",{"items":[rows[0]]},[rows[0]]))
        self.assertFalse(p.matches("ruxbase",{"items":[rows[1]]},[rows[0]]))
        self.assertFalse(p.matches("ruxbase",{"items":[rows[0],rows[0]]},[rows[0]]))
        self.assertTrue(p.matches("supabase",[],[]))
        self.assertFalse(p.matches("supabase",[rows[0]],[]))

    def test_full_probe_and_bad_page(self):
        manifest={"post_count":200,"seed":42}
        def fake(origin,method,path,headers):
            token=headers.get("Authorization")
            if not token:
                return 404,None,1
            tenant=int(token[-1])
            q=parse_qs(urlsplit(path).query)
            threshold=int(q["filter"][0].split()[-1])
            offset=int(q["page"][0])-1
            rows=sorted((r for r in dataset.rows("posts",200,42) if r["tenant_id"]==dataset.record_id("t",tenant)
                         and r["n"]>=threshold),key=lambda x:(x["n"],x["id"]))
            return 200,{"items":rows[offset:offset+1]},1
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            with patch.object(p.auth_probe,"request",side_effect=fake):
                out=p.run("ruxbase","http://127.0.0.1:18090",manifest,["token0","token1"],{})
                self.assertEqual(out["status"],"DIAGNOSTIC_PASS")
                self.assertGreaterEqual(out["empty_pages"],8)
                self.assertEqual(out["anonymous_denied"],2)
                self.assertNotIn("token0",json.dumps(out))
            result={}
            with patch.object(p.auth_probe,"request",return_value=(200,{"items":[]},1)):
                with self.assertRaises(ValueError):
                    p.run("ruxbase","http://127.0.0.1:18090",manifest,["token0","token1"],result)
                self.assertEqual(result["status"],"INCOMPLETE")
                self.assertEqual(result["checks"][0]["status"],"FAIL")
