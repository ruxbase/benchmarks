import unittest
from unittest.mock import patch
import read_bench as r
import dataset


class ReadTests(unittest.TestCase):
    def manifest(self):
        return {"profile":"small","post_count":200,"seed":42}

    def test_equivalent_paths_and_fields(self):
        for platform in r.RANKED:
            p=r.plan(platform,"http://127.0.0.1:18090",self.manifest(),0,100,10)
            self.assertEqual(len(p["records"]),2)
            self.assertEqual(p["records"][0]["expected"],next(dataset.rows("posts",200,42)))
            self.assertNotEqual(p["foreign"]["expected"]["tenant_id"],p["records"][0]["expected"]["tenant_id"])
            if platform=="trailbase":
                self.assertTrue(p["records"][0]["path"].endswith("/1"))
            elif platform=="supabase":
                self.assertIn("id=eq.p00000000000000",p["records"][0]["path"])
            else:
                self.assertTrue(p["records"][0]["path"].endswith("/p00000000000000"))

    def test_origin_and_budget(self):
        for origin in ["http://example.com:8090","https://127.0.0.1:8090","http://localhost:8090","http://127.0.0.1:8090/a","http://x@127.0.0.1:8090"]:
            with self.subTest(origin=origin),self.assertRaises(ValueError):
                r.target_origin(origin)
        for rate,seconds in [(1,10),(100,46),(100,9)]:
            with self.assertRaises(ValueError):
                r.plan("ruxbase","http://127.0.0.1:8090",self.manifest(),0,rate,seconds)

    def test_summary(self):
        s={"valid":90,"invalid":5,"dropped":5,"within_slo":80,"iterations":95,"latency_ms":{"count":90,"p(50)":10,"p(95)":20,"p(99)":30}}
        o=r.validate_summary(s,10,10)
        self.assertEqual(o["valid_ops_per_second"],9)
        self.assertEqual(o["slo_goodput_per_second"],8)
        self.assertEqual(o["error_fraction"],0.1)
        self.assertEqual(o["observed_offers"],100)
        extra=r.validate_summary(dict(s,dropped=6),10,10)
        self.assertEqual(extra["terminal_tick_delta"],1)
        self.assertAlmostEqual(extra["error_fraction"],11/101)
        for bad in (dict(s,valid=91),dict(s,within_slo=99),dict(s,latency_ms={"count":89}),dict(s,dropped=None),dict(s,dropped=4),dict(s,dropped=7),dict(s,iterations=94)):
            with self.assertRaises(ValueError):
                r.validate_summary(bad,10,10)

    def test_failure_classification_exact_and_legacy(self):
        summary={"valid":90,"invalid":5,"dropped":5,"within_slo":80,"iterations":95,
                 "latency_ms":{"count":90,"p(50)":10,"p(95)":20,"p(99)":30}}
        self.assertNotIn("failure_counts",r.validate_summary(summary,10,10))
        with self.assertRaises(ValueError):
            r.validate_failures(summary,required=True)
        counts=dict.fromkeys(r.FAILURE_KEYS,0)
        counts.update(semantic_mismatch=1,transport_timeout=3,http_5xx=1)
        summary["failure_counts"]=counts
        self.assertEqual(r.validate_summary(summary,10,10)["failure_counts"],counts)
        for bad in (dict(counts,http_other=1),dict(counts,semantic_mismatch=True),
                    dict(counts,unknown=0),{k:v for k,v in counts.items() if k!="http_429"},None):
            with self.assertRaises(ValueError):
                r.validate_summary(dict(summary,failure_counts=bad),10,10)

    def test_failure_counts_csv_compatibility(self):
        import csv
        import io
        import json
        import report
        counts=dict.fromkeys(r.FAILURE_KEYS,0)
        counts["transport_timeout"]=1
        out=io.StringIO()
        writer=csv.DictWriter(out,fieldnames=report.COLUMNS)
        writer.writeheader()
        writer.writerows(report.csv_rows([{"platform":"appwrite","failure_counts":counts},
                                         {"platform":"ruxbase"}]))
        rows=list(csv.DictReader(io.StringIO(out.getvalue())))
        self.assertEqual(json.loads(rows[0]["failure_counts"]),counts)
        self.assertEqual(rows[1]["failure_counts"],"")

    def test_finite_scheduler_requires_exact_nominal_count(self):
        summary={"valid":1027,"invalid":2491,"dropped":1482,"within_slo":2,"iterations":3518,
                 "latency_ms":{"count":1027,"p(50)":10,"p(95)":20,"p(99)":30},
                 "arrival_scheduler":r.ARRIVAL_SCHEDULER}
        result=r.validate_summary(summary,500,10)
        self.assertEqual(result["observed_offers"],5000)
        self.assertEqual(result["arrival_scheduler"],r.ARRIVAL_SCHEDULER)
        for dropped in (1481,1483,1489):
            with self.assertRaises(ValueError):
                r.validate_summary(dict(summary,dropped=dropped),500,10)
        with self.assertRaises(ValueError):
            r.validate_summary(dict(summary,arrival_scheduler="unknown"),500,10)
        legacy=dict(summary,dropped=1483)
        legacy.pop("arrival_scheduler")
        self.assertEqual(r.validate_summary(legacy,500,10)["observed_offers"],5001)

    def test_finite_scheduler_report_separate_from_legacy(self):
        import json
        import tempfile
        from pathlib import Path
        import report
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"receipt.json"
            row={"kind":"POINT_READ_DIAGNOSTIC","mode":"read","platform":"appwrite","ranked_ready":False,
                 "rate":500,"seconds":10,"repeat":1,"tenant":0,"fixture":self.manifest(),
                 "status":"INCOMPLETE","trials":[]}
            path.write_text(json.dumps(row))
            legacy,_=report.extract(path)
            row["arrival_scheduler"]=r.ARRIVAL_SCHEDULER
            path.write_text(json.dumps(row))
            current,_=report.extract(path)
            self.assertNotEqual(current["arrival_scheduler"],legacy["arrival_scheduler"])
            row["arrival_scheduler"]="unknown"
            path.write_text(json.dumps(row))
            with self.assertRaises(ValueError): report.extract(path)

    def test_missing_credentials(self):
        with patch.dict("os.environ",{"BENCH_USER_TOKEN":"synthetic"},clear=True):
            self.assertEqual(r.credentials("ruxbase"),{"BENCH_USER_TOKEN":"synthetic"})
            with self.assertRaises(ValueError):
                r.credentials("supabase")


if __name__=="__main__":
    unittest.main()
