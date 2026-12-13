import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import dataset
import seed_supabase as s


class SupabaseSeedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        p = patch.object(dataset, "load_profiles", return_value={"dataset_rows": {"small": 200}})
        p.start()
        self.addCleanup(p.stop)
        self.manifest = dataset.generate(self.root / "fixture")
        self.mapping = {r["id"]: str(uuid.UUID(int=i+1)) for i, r in enumerate(dataset.rows("users", 200, 42))}
        self.mapfile = self.root / "map.json"
        self.mapfile.write_text(json.dumps(self.mapping))

    def test_export(self):
        target = self.root / "seed.sql"
        result = s.export_sql(self.root / "fixture", self.mapfile, target, True)
        sql = target.read_text()
        self.assertEqual(result["status"], "SQL_EXPORTED_NOT_EXECUTED")
        self.assertEqual(result["rows"], 1100)
        self.assertFalse(result["ranked_ready"])
        self.assertEqual(sql.count("FROM STDIN"), 5)
        self.assertEqual(sql.count("ENABLE ROW LEVEL SECURITY"), 5)
        self.assertIn("WITH CHECK", sql)
        self.assertIn("auth email mismatch", sql)
        self.assertNotIn("DROP TABLE", sql)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            s.export_sql(self.root / "fixture", self.mapfile, target, True)

    def test_confirmation(self):
        with self.assertRaises(ValueError):
            s.export_sql(self.root / "fixture", self.mapfile, self.root / "out.sql")

    def test_invalid_map(self):
        first, second = list(self.mapping)[:2]
        for bad in ({}, dict(self.mapping, **{first: self.mapping[second]}), dict(self.mapping, **{first: "invalid"}), dict(self.mapping, **{first: str(uuid.UUID(int=0))})):
            with self.subTest(), self.assertRaises(ValueError):
                s.auth_mapping(self.manifest, bad)


if __name__ == "__main__":
    unittest.main()
