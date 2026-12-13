import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

import dataset
import query_relations as r


class RelationTests(unittest.TestCase):
    def test_native_paths_and_identity(self):
        comment=next(dataset.rows("comments",200,42))
        ident=comment["id"]
        self.assertEqual(r.path_for("ruxbase","comments",ident,comment.keys()),
                         "/api/collections/bench_comments/records/"+ident)
        self.assertEqual(r.path_for("trailbase","comments",ident,comment.keys()),"/api/records/v1/bench_comments/1")
        self.assertEqual(r.path_for("appwrite","comments",ident,comment.keys()),"/v1/tablesdb/bench/tables/bench_comments/rows/"+ident)
        q=parse_qs(urlsplit(r.path_for("supabase","comments",ident,comment.keys())).query)
        self.assertEqual(q["id"],["eq."+ident])
        with self.assertRaises(ValueError):
            r.path_for("ruxbase","comments","../posts",comment.keys())
        with self.assertRaises(ValueError):
            r.path_for("ruxbase","posts",ident,comment.keys())

    def test_complete_graphs_and_negative_access(self):
        manifest={"post_count":200,"seed":42}
        rows={table:{x["id"]:x for x in dataset.rows(table,200,42)} for table in r.TABLES}
        def request(origin,method,path,headers):
            _,_,_,collection,_,ident=path.split("/")
            row=rows[collection.removeprefix("bench_")][ident]
            if headers.get("Authorization")!="token"+str(int(row["tenant_id"][1:],16)):
                return 404,None,1
            return 200,row,1
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            with patch.object(r.auth_probe,"request",side_effect=request):
                out=r.run("ruxbase","http://127.0.0.1:18090",manifest,["token0","token1"],{})
            self.assertEqual((out["graphs"],out["verified_records"],out["verified_links"],out["foreign_denied"],out["anonymous_denied"]),(4,12,8,12,12))
            self.assertEqual(out["status"],"DIAGNOSTIC_PASS")
            self.assertNotIn("token0",json.dumps(out))
            def leak(origin,method,path,headers):
                _,_,_,collection,_,ident=path.split("/")
                return 200,rows[collection.removeprefix("bench_")][ident],1
            partial={}
            with patch.object(r.auth_probe,"request",side_effect=leak):
                with self.assertRaises(ValueError):
                    r.run("ruxbase","http://127.0.0.1:18090",manifest,["token0","token1"],partial)
            self.assertEqual(partial["status"],"INCOMPLETE")
            self.assertEqual(partial["checks"][-1]["status"],"FAIL")

    def test_mismatched_reference_rejected(self):
        row=next(dataset.rows("comments",200,42))
        with self.assertRaises(ValueError):
            r.canonical("ruxbase",dict(row,post_id="p00000000000001"),row)

    def test_trailbase_non_post_records_and_strict_post_boolean(self):
        for table in ("comments","categories","posts"):
            row=next(dataset.rows(table,200,42))
            native=dict(row,id=1,logical_id=row["id"])
            if table=="posts":
                native["published"]=int(row["published"])
            self.assertEqual(r.canonical("trailbase",native,row),row)
            for bad in (dict(native,id=2),dict(native,logical_id="wrong"),dict(native,tenant_id="wrong")):
                with self.assertRaises(ValueError):
                    r.canonical("trailbase",bad,row)
            if table=="posts":
                for bad_value in (None,2,"1",1.0):
                    with self.assertRaises(ValueError):
                        r.canonical("trailbase",dict(native,published=bad_value),row)
                missing=dict(native)
                del missing["published"]
                with self.assertRaises(ValueError):
                    r.canonical("trailbase",missing,row)
