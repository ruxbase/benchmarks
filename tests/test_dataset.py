import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dataset


class DatasetTests(unittest.TestCase):
    def setUp(self):
        # Tiny deterministic profile for unit tests; CI also exercises the real small profile.
        self.p = patch.object(dataset, "load_profiles", return_value={"dataset_rows": {"small": 200, "medium": 400, "large": 600}})
        self.p.start()
        self.addCleanup(self.p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_reproducible_and_verified(self):
        a, b = self.root / "a", self.root / "b"
        ma = dataset.generate(a, "small", 42)
        mb = dataset.generate(b, "small", 42)
        self.assertEqual(ma, mb)
        self.assertEqual(ma, dataset.verify(a))
        self.assertEqual(ma["total_rows"], 1100)
        for p in a.iterdir():
            self.assertEqual(p.read_bytes(), (b / p.name).read_bytes())

    def test_seed_changes_payload_not_identity(self):
        a = list(dataset.rows("posts", 200, 1))
        b = list(dataset.rows("posts", 200, 2))
        self.assertEqual([x["id"] for x in a], [x["id"] for x in b])
        self.assertNotEqual([x["body"] for x in a], [x["body"] for x in b])

    def test_relations_and_tenant_isolation(self):
        tables = {t: {r["id"]: r for r in dataset.rows(t, 200, 42)} for t in dataset.TABLES}
        for table, count in (("tenants", 100), ("users", 200), ("categories", 400), ("posts", 200), ("comments", 200)):
            self.assertEqual(len(tables[table]), count)
            self.assertTrue(all(len(k) == 15 and k.isalnum() for k in tables[table]))
        for u in tables["users"].values():
            self.assertIn(u["tenant_id"], tables["tenants"])
        for g in tables["categories"].values():
            self.assertIn(g["tenant_id"], tables["tenants"])
        for p in tables["posts"].values():
            self.assertEqual(tables["users"][p["author_id"]]["tenant_id"], p["tenant_id"])
            self.assertEqual(tables["categories"][p["category_id"]]["tenant_id"], p["tenant_id"])
            self.assertEqual(len(p["body"]), 256)
        for c in tables["comments"].values():
            p = tables["posts"][c["post_id"]]
            self.assertEqual(p["tenant_id"], c["tenant_id"])
            self.assertEqual(tables["users"][c["author_id"]]["tenant_id"], c["tenant_id"])
            self.assertNotEqual(p["author_id"], c["author_id"])

    def test_reject_existing_output(self):
        with self.assertRaises(FileExistsError):
            dataset.generate(self.root)

    def test_invalid_seed_and_profile(self):
        for profile, seed in (("other", 42), ("small", -1), ("small", 2**32), ("small", True)):
            with self.subTest(profile=profile, seed=seed), self.assertRaises(ValueError):
                dataset.generate(self.root / "bad", profile, seed)
        self.assertFalse((self.root / "bad").exists())

    def test_detect_modified_data_even_with_rewritten_hash(self):
        out = self.root / "a"
        m = dataset.generate(out)
        f = out / "posts.jsonl"
        data = f.read_bytes().replace(b'"published":true', b'"published":false', 1)
        f.write_bytes(data)
        m["tables"]["posts"]["sha256"] = hashlib.sha256(data).hexdigest()
        (out / "manifest.json").write_text(json.dumps(m))
        with self.assertRaises(ValueError):
            dataset.verify(out)

    def test_detect_extra_row_or_missing_file(self):
        out = self.root / "a"
        dataset.generate(out)
        f = out / "comments.jsonl"
        with f.open("ab") as fp:
            fp.write(b"{}\n")
        with self.assertRaises(ValueError):
            dataset.verify(out)
        f.unlink()
        with self.assertRaises(ValueError):
            dataset.verify(out)

    def test_detect_manifest_mismatch(self):
        out = self.root / "a"
        m = dataset.generate(out)
        m["total_rows"] += 1
        (out / "manifest.json").write_text(json.dumps(m))
        with self.assertRaises(ValueError):
            dataset.verify(out)


if __name__ == "__main__":
    unittest.main()
