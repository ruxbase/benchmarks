import tempfile
import unittest
from pathlib import Path

import secret_scan as s

FAKE = "fake-value-1234567890"


class SecretScanTests(unittest.TestCase):
    def test_flags_credential_urls_and_keyed_values(self):
        self.assertEqual(s.findings(f"postgres://bench_owner:{FAKE}@postgres:5432/ruxbase"), ["url-credential"])
        self.assertIn("keyed:postgres_password", s.findings(f'"POSTGRES_PASSWORD": "{FAKE}"'))
        self.assertIn("keyed:bench_db_password", s.findings(f"BENCH_DB_PASSWORD={FAKE}"))

    def test_placeholders_and_redactions_are_not_findings(self):
        for text in ('"POSTGRES_PASSWORD": "${BENCH_DB_PASSWORD:?required}"',
                     "postgres://u:${BENCH_DB_PASSWORD:?required}@postgres:5432/ruxbase",
                     'DATABASE_URL=postgres://u:<redacted>@h/db', 'password: ""'):
            with self.subTest(text=text):
                self.assertEqual(s.findings(text), [])

    def test_boolean_and_numeric_flags_named_password_are_not_findings(self):
        for text in ('"wrong_password_refused": true', '"password_policy_length": 12', '"token_count": null'):
            with self.subTest(text=text):
                self.assertEqual(s.findings(text), [])

    def test_findings_never_return_the_value(self):
        for kind in s.findings(f"postgres://u:{FAKE}@h/d BENCH_DB_PASSWORD={FAKE}"):
            self.assertNotIn(FAKE, kind)

    def test_deployment_env_is_a_credential_store_and_other_hidden_files_are_not_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(f"BENCH_DB_PASSWORD={FAKE}\n")
            (root / "stray.stdout").write_text(f"BENCH_DB_PASSWORD={FAKE}\n")
            self.assertEqual(s.scan_tree(root), {"stray.stdout": ["keyed:bench_db_password"]})

    def test_tree_scan_reports_names_not_values_and_skips_credential_stores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "leak.stderr").write_text(f"connect postgres://u:{FAKE}@h/d\n")
            (root / "clean.json").write_text('{"status": "PASS"}')
            (root / "users.local.json").write_text(f'{{"password": "{FAKE}"}}')
            report = s.scan_tree(root)
            self.assertEqual(report, {"leak.stderr": ["url-credential"]})
            self.assertNotIn(FAKE, str(report))


if __name__ == "__main__":
    unittest.main()
