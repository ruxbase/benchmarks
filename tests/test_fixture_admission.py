import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dataset
import fixture_admission as f


class FixtureAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.manifest=dataset.manifest_header("medium",42,200)
        for table in dataset.TABLES:
            raw=b"".join(dataset.encoded(row) for row in dataset.rows(table,200,42))
            self.manifest["tables"][table]={"rows":len(raw.splitlines()),"sha256":hashlib.sha256(raw).hexdigest()}
        self.manifest["total_rows"]=1100
        self.scan=self.root/"scan"
        self.scan.mkdir()
        for table in dataset.TABLES:
            (self.scan/(table+".jsonl")).write_bytes(b"".join(dataset.encoded(row) for row in dataset.rows(table,200,42)))

    def test_exact_rows_and_hashes(self):
        result=f.verify_scan(self.scan,self.manifest)
        self.assertEqual(result,self.manifest["tables"])

    def test_content_mismatch_even_when_count_unchanged(self):
        p=self.scan/"posts.jsonl"
        rows=p.read_bytes().splitlines(keepends=True)
        row=json.loads(rows[0])
        row["published"]=int(row["published"])
        rows[0]=dataset.encoded(row)
        p.write_bytes(b"".join(rows))
        with self.assertRaises(ValueError): f.verify_scan(self.scan,self.manifest)

    def test_reject_truncated_duplicate_and_extra(self):
        p=self.scan/"comments.jsonl"
        original=p.read_bytes()
        lines=original.splitlines(keepends=True)
        for bad in (b"".join(lines[:-1]),lines[0]+original,b"".join(lines[::-1])):
            p.write_bytes(bad)
            with self.assertRaises(ValueError): f.verify_scan(self.scan,self.manifest)
        p.write_bytes(original)
        (self.scan/"unexpected").touch()
        with self.assertRaises(ValueError): f.verify_scan(self.scan,self.manifest)

    def test_reject_symlink(self):
        p=self.scan/"tenants.jsonl"
        other=self.root/"other"
        p.rename(other)
        p.symlink_to(other)
        with self.assertRaises(ValueError): f.verify_scan(self.scan,self.manifest)

    def test_competitive_scope_never_accepts_small_shim(self):
        with patch.object(dataset,"verify",return_value=self.manifest):
            with self.assertRaises(ValueError): f.fixture(self.root)

    def test_compare_requires_all_platforms_and_matching_exact_rows(self):
        fixture={"schema":1,"profile":"medium","seed":42,"post_count":100000,"tenants":100,
                 "format":"canonical-jsonl","total_rows":200700,"tables":{}}
        counts={"tenants":100,"users":200,"categories":400,"posts":100000,"comments":100000}
        fixture["tables"]={k:{"rows":v,"sha256":"a"*64} for k,v in counts.items()}
        receipts={p:{"schema":1,"kind":"CANONICAL_SCAN_CONTENT_REVIEW_REQUIRED",
                     "status":"CONTENT_MATCH_REVIEW_REQUIRED","ranked_ready":False,
                     "platform":p,"fixture":fixture,"observed_tables":fixture["tables"],
                     "provenance":"OPERATOR_EXPORT_NOT_AUTHENTICATED"} for p in f.PLATFORMS}
        result=f.compare(fixture,receipts)
        self.assertFalse(result["ranked_ready"])
        self.assertEqual(result["status"],"FOUR_SCAN_CONTENT_MATCH_REVIEW_REQUIRED")
        for bad in ({k:v for k,v in receipts.items() if k!="trailbase"},
                    dict(receipts,appwrite=dict(receipts["appwrite"],platform="ruxbase")),
                    dict(receipts,appwrite=dict(receipts["appwrite"],observed_tables={})),
                    dict(receipts,appwrite=dict(receipts["appwrite"],ranked_ready=True))):
            with self.assertRaises(ValueError): f.compare(fixture,bad)
