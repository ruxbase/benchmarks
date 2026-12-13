import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dataset
import reference as ref
import resources as res


class ReferenceTests(unittest.TestCase):
    def test_export_and_verify(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":200}}):
            root=Path(tmp)
            dataset.generate(root/"fixture")
            result=ref.export_sql(root/"fixture",root/"seed.sql",True)
            self.assertEqual(result["rows"],200)
            self.assertFalse(result["ranked_ready"])
            self.assertIn("COPY bench_reference_posts",(root/"seed.sql").read_text())
            with self.assertRaises(FileExistsError):
                ref.export_sql(root/"fixture",root/"seed.sql",True)
            with (root/"rows.csv").open("w",newline="") as f:
                w=csv.writer(f)
                for row in dataset.rows("posts",200,42):
                    w.writerow([("t" if row[k] else "f") if type(row[k]) is bool else row[k] for k in ref.FIELDS])
            self.assertEqual(ref.verify_csv(root/"fixture",root/"rows.csv")["rows"],200)
            with (root/"rows.csv").open("a") as f:
                f.write("wrong\n")
            with self.assertRaises(ValueError):
                ref.verify_csv(root/"fixture",root/"rows.csv")

    def test_no_confirmation(self):
        with self.assertRaises(ValueError):
            ref.export_sql("missing","missing")


class ResourcesTests(unittest.TestCase):
    def test_sample_complete(self):
        ids={"a"*64:{}, "b"*64:{}}
        lines="\n".join(json.dumps({"ID":i,"CPUPerc":cpu,"MemUsage":mem}) for i,cpu,mem in [
            ("a"*12,"150.00%","32MiB / 1GiB"),("b"*64,"0.25%","128kB / 2GB")])
        result=res.parse_stats(lines,ids)
        self.assertEqual(result["a"*64]["cpu_percent"],150)
        self.assertEqual(result["a"*64]["memory_bytes"],32*1024**2)
        self.assertEqual(result["b"*64]["memory_limit_bytes"],2*1000**3)

    def test_missing_duplicate_invalid(self):
        ids={"a"*64:{},"b"*64:{}}
        row=json.dumps({"ID":"a"*12,"CPUPerc":"0.00%","MemUsage":"1MiB / 1GiB"})
        for lines in (row,row+"\n"+row,row.replace("0.00%","--")):
            with self.subTest(lines=lines),self.assertRaises(ValueError):
                res.parse_stats(lines,ids)

    def test_guard_before_docker(self):
        with patch.object(res,"docker") as docker:
            with self.assertRaises(ValueError):
                res.collect("bench-test",["db"],"/tmp/never-created-bench.json")
            docker.assert_not_called()


if __name__=="__main__":
    unittest.main()
