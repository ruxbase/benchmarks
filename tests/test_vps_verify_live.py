import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import platform_envelope as p
import vps_envelope as v
from test_compose_normalize import SECRET, original_model, resolved


class VerifyLiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.original = self.root / "compose.json"
        self.original.write_text(json.dumps(original_model()))
        self.patches = [patch.object(p, "expected_services", return_value={"app", "postgres"}),
                        patch.object(v, "image_defaults", return_value={"app": {"Entrypoint": None, "Cmd": None}, "postgres": {"Entrypoint": None, "Cmd": None}})]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.tmp.cleanup()

    def run_with(self, effective):
        with patch.object(v, "compose_config_in_memory", return_value=effective):
            return v.verify_live("ruxbase", str(self.original), str(self.root), str(self.root / "override.yml"))

    def test_positive_returns_digest_without_secret_or_files(self):
        before = sorted(os.listdir(self.root))
        result = self.run_with(resolved(original_model()))
        self.assertEqual(result["status"], "RESOURCE_DELTA_REVIEW_REQUIRED")
        self.assertFalse(result["ranked_ready"])
        self.assertEqual(len(result["normalized_effective_sha256"]), 64)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual(sorted(os.listdir(self.root)), before)

    def test_digest_is_stable_and_secret_independent(self):
        a = self.run_with(resolved(original_model(), secret="first-secret-value"))
        b = self.run_with(resolved(original_model(), secret="second-secret-value"))
        self.assertEqual(a["normalized_effective_sha256"], b["normalized_effective_sha256"])

    def test_refuses_reintroduced_memory_limit(self):
        bad = resolved(original_model())
        bad["services"]["app"]["mem_limit"] = 2048
        with self.assertRaises(ValueError):
            self.run_with(bad)

    def test_refuses_non_disposable_project_name(self):
        model = original_model()
        model["name"] = "production"
        self.original.write_text(json.dumps(model))
        with self.assertRaises(ValueError):
            self.run_with(resolved(original_model()))


if __name__ == "__main__":
    unittest.main()
