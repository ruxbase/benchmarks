import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dataset
import seed_ruxbase as s


class FakeClient:
    """Protocol double; not evidence of the actual Ruxbase authorization implementation."""
    def __init__(self):
        self.calls = 0
        self.collections = {}
        self.records = {}
        self.leak = False
        self.bad_batch = False

    def request(self, method, path, token=None, body=None):
        from urllib.parse import parse_qs, urlsplit
        self.calls += 1
        parsed = urlsplit(path)
        parts = parsed.path.split("/")
        if path.endswith("/auth-with-password"):
            if parts[3] == "_superusers":
                return 200, {"token": "admin"}
            r = next(r for r in self.records[parts[3]].values() if r["email"] == body["identity"])
            return 200, {"token": r["id"], "record": {"id": r["id"], "collectionName": parts[3]}}
        if path == "/api/settings":
            return 200, {"batch": {"enabled": True, "maxRequests": 50, "timeout": 30}}
        if path == "/api/collections" and method == "POST":
            name = body["name"]
            self.collections[name] = body
            self.records[name] = {}
            return 200, {"name": name, "id": name}
        if len(parts) == 4:
            return (200, {}) if parts[3] in self.collections else (404, None)
        if path == "/api/batch":
            result = []
            for request in body["requests"]:
                name = request["url"].split("/")[3]
                row = {k: v for k, v in request["body"].items() if k not in ("password", "passwordConfirm")}
                self.records[name][row["id"]] = row
                result.append({"status": 200, "body": {"id": row["id"]}})
            if self.bad_batch:
                result[-1]["body"]["id"] = "wrong"
            return 200, result
        records = self.records[parts[3]]
        tenant = None if token == "admin" else self.records.get(s.NAMES["users"], {}).get(token, {}).get("tenant_id")
        if len(parts) == 6:
            row = records.get(parts[5])
            if row is None:
                return 404, None
            if token != "admin" and row.get("tenant_id") != tenant and not self.leak:
                return 404, None
            if method == "PATCH":
                if token != "admin" and ("tenant_id" in body or row.get("author_id") != token):
                    return 404, None
                row.update(body)
            return 200, dict(row)
        rows = sorted(records.values(), key=lambda r: r["id"])
        if token != "admin":
            rows = [r for r in rows if r.get("tenant_id") == tenant]
        q = parse_qs(parsed.query)
        page, limit = int(q.get("page", ["1"])[0]), int(q.get("perPage", ["20"])[0])
        return 200, {"totalItems": len(rows), "items": rows[(page-1)*limit:page*limit]}


class SeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        p = patch.object(dataset, "load_profiles", return_value={"dataset_rows": {"small": 200}})
        p.start()
        self.addCleanup(p.stop)
        self.manifest = dataset.generate(self.root / "fixture")

    def test_seed_and_probes(self):
        c = FakeClient()
        out = self.root / "out"
        r = s.seed(c, self.manifest, "admin", "fake-admin-secret", out)
        self.assertEqual(r["status"], "DIAGNOSTIC_PASS")
        self.assertEqual(sum(r["verified_rows"].values()), 1100)
        self.assertFalse(r["ranked_ready"])
        self.assertFalse(r["strict_rls_verified"])
        self.assertEqual(r["probes"]["forbidden_updates_denied_and_verified"], 2)
        self.assertEqual((out / "users.local.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("fake-admin-secret", (out / "receipt.json").read_text())
        self.assertNotIn("password", (out / "receipt.json").read_text())

    def test_existing_collection_rejected(self):
        c = FakeClient()
        c.collections[s.NAMES["posts"]] = {}
        with self.assertRaises(s.SeedError):
            s.seed(c, self.manifest, "admin", "secret", self.root / "out")
        self.assertFalse((self.root / "out").exists())

    def test_leak_fails_and_retains_incomplete_receipt(self):
        c = FakeClient()
        c.leak = True
        out = self.root / "out"
        with self.assertRaises(s.SeedError):
            s.seed(c, self.manifest, "admin", "secret", out)
        self.assertEqual(json.loads((out / "receipt.json").read_text())["status"], "INCOMPLETE")

    def test_batch_failure(self):
        c = FakeClient()
        c.bad_batch = True
        out = self.root / "out"
        with self.assertRaises(s.SeedError):
            s.seed(c, self.manifest, "admin", "secret", out)
        self.assertEqual(json.loads((out / "receipt.json").read_text())["status"], "INCOMPLETE")

    def test_schema_relations_and_permissions(self):
        ids = {t: "native_" + t for t in dataset.TABLES}
        spec = s.schema("posts", ids)
        self.assertIsNone(spec["createRule"])
        self.assertIsNone(spec["deleteRule"])
        self.assertIn("@request.body.tenant_id:changed = false", spec["updateRule"])
        self.assertEqual(spec["fields"][0]["collectionId"], ids["tenants"])

    def test_persisted_row_mismatch(self):
        c = FakeClient()
        s.seed(c, self.manifest, "admin", "secret", self.root / "out")
        c.records[s.NAMES["posts"]][dataset.record_id("p", 0)]["body"] = "bad"
        with self.assertRaises(s.SeedError):
            s.verify_table(c, "posts", self.manifest, "admin")

    def test_deadline_before_request(self):
        c = s.Client(18090, 0)
        with self.assertRaises(s.SeedError):
            c.request("GET", "/api/health")
        self.assertEqual(c.calls, 0)


if __name__ == "__main__":
    unittest.main()
