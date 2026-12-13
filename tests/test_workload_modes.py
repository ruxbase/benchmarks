import unittest
import json
from urllib.parse import urlsplit,parse_qs
import read_bench as r


class WorkloadTests(unittest.TestCase):
    def plan(self,platform="ruxbase",posts=10000,rate=10,seconds=10):
        return r.plan(platform,"http://127.0.0.1:18090",{"profile":"small","post_count":posts,"seed":42},0,rate,seconds)

    def test_query_contract(self):
        for platform in r.RANKED:
            p=r.extend_plan(self.plan(platform),"query")
            self.assertEqual(len(p["queries"]),4)
            for i,q in enumerate(p["queries"]):
                self.assertTrue(q["path"].startswith("/"))
                self.assertLessEqual(len(q["expected"]),10)
                self.assertTrue(all(x["tenant_id"]=="t00000000000000" and x["n"]>=i*250000 for x in q["expected"]))
                self.assertEqual(q["expected"],sorted(q["expected"],key=lambda x:(x["n"],x["id"])))

    def test_appwrite_native_query_wire_contract(self):
        qs=parse_qs(urlsplit(r.query_path("appwrite",250000,10)).query)
        self.assertEqual(set(qs),{f"queries[{i}]" for i in range(4)})
        self.assertEqual([json.loads(qs[f"queries[{i}]"][0]) for i in range(4)],[
            {"method":"greaterThanEqual","attribute":"n","values":[250000]},
            {"method":"orderAsc","attribute":"n","values":[]},
            {"method":"orderAsc","attribute":"$id","values":[]},
            {"method":"limit","values":[10]}])

    def test_unique_owned_mutations(self):
        for platform in ("ruxbase","supabase","trailbase"):
            for pct in (5,20,50):
                p=r.extend_plan(self.plan(platform),"mixed",pct)
                self.assertEqual(p["write_response_contract"],"empty_ack_then_readback" if platform=="trailbase" else "full_record")
                self.assertEqual(len(p["writes"]),101*pct//100)
                ids={w["expected"]["id"] for w in p["writes"]}
                self.assertEqual(len(ids),len(p["writes"]))
                self.assertFalse(ids.intersection(i["expected"]["id"] for i in p["reads"]))
                for w in p["writes"]:
                    self.assertEqual(w["expected"]["author_id"],"u00000000000000")
                    self.assertNotEqual(w["expected"]["title"],w["updated"]["title"])
                    self.assertEqual({k:v for k,v in w["expected"].items() if k!="title"},{k:v for k,v in w["updated"].items() if k!="title"})

    def test_unsupported_mutations_fail_closed(self):
        for p in (self.plan("appwrite"),self.plan("trailbase",posts=200),self.plan(posts=200),self.plan(rate=100)):
            with self.assertRaises(ValueError):
                r.extend_plan(p,"mixed")

    def test_restoration_accounting(self):
        p=r.extend_plan(self.plan(),"mixed",20)
        base={"counts":{"iterations":101,"valid":101}}
        good={"write_attempts":20,"valid_writes":20,"persisted_writes":20,"restored_writes":20,"restore_failures":0}
        self.assertTrue(r.validate_mode(good,dict(base),"mixed",p)["mutation_verified"])
        self.assertFalse(r.validate_mode(dict(good,restored_writes=19),dict(base),"mixed",p)["mutation_verified"])
        with self.assertRaises(ValueError):
            r.validate_mode(dict(good,write_attempts=19),dict(base),"mixed",p)


if __name__=="__main__":
    unittest.main()
