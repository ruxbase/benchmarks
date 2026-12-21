import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import deployment as d


class DeploymentTests(unittest.TestCase):
    def test_prepare_and_secret_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkout = root / "source"
            checkout.mkdir()
            out = root / "deployment"
            with patch.object(d, "verify_source", return_value={"commit": "a"*40, "tree": "b"*40}), patch.object(d, "git", return_value=""):
                receipt = d.prepare_ruxbase(checkout, out)
                with self.assertRaises(FileExistsError):
                    d.prepare_ruxbase(checkout, out)
            model = json.loads((out / "compose.json").read_text())
            secret = (out / ".env").read_text().strip().split("=", 1)[1]
            self.assertEqual(len(secret), 64)
            self.assertNotIn(secret, (out / "compose.json").read_text())
            self.assertNotIn(secret, (out / "receipt.json").read_text())
            self.assertEqual(os.stat(out / ".env").st_mode & 0o777, 0o600)
            self.assertNotIn("ports", model["services"]["postgres"])
            self.assertEqual(model["services"]["app"]["ports"][0]["host_ip"], "127.0.0.1")
            self.assertFalse(receipt["ranked_ready"])
            self.assertEqual(receipt["status"], "PREPARED_NOT_STARTED")

    def test_reject_ignored_build_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(d, "verify_source", return_value={"commit": "a"*40, "tree": "b"*40}), patch.object(d, "git", return_value="ignored"):
                with self.assertRaises(ValueError):
                    d.prepare_ruxbase(root, root.parent / "unused-test-output")

    def test_invalid_port_and_project(self):
        for project, port in (("unsafe", 18090), ("rbbench-"+"a"*12, 80)):
            with self.assertRaises(ValueError):
                d.compose_model("/tmp/source", "a"*40, project, port)

    def test_no_output_inside_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                d.prepare_ruxbase(tmp, Path(tmp) / "out")

    def test_inventory_pass_not_runtime(self):
        model = {"services": {"db": {"image": d.PG_IMAGE, "cpus": 3, "mem_limit": "4g", "environment": {"PASSWORD": "fake-secret"}, "volumes": [{"type": "volume", "source": "data", "target": "/data"}]}}}
        r = d.inventory(model)
        self.assertEqual(r["status"], "STATIC_CHECK_PASS")
        self.assertFalse(r["ranked_ready"])
        self.assertFalse(r["runtime_verified"])
        self.assertNotIn("fake-secret", json.dumps(r))

    def test_inventory_rejects_unbounded_and_exposure(self):
        r = d.inventory({"services": {"api": {"image": "api:latest", "ports": [{"published": "80"}], "privileged": True, "volumes": [{"type": "bind", "source": "/var/run/docker.sock"}]}}})
        self.assertEqual(r["status"], "REVIEW_REQUIRED")
        self.assertGreaterEqual(len(r["issues"]), 5)

    def test_inventory_rejects_over_budget(self):
        r = d.inventory({"services": {"db": {"image": d.PG_IMAGE, "cpus": 6, "mem_limit": "7g"}}})
        self.assertIn("aggregate limits exceed selected stack budget", r["issues"])

    def test_inventory_rejects_conflicting_limits(self):
        r = d.inventory({"services": {"db": {"image": d.PG_IMAGE, "cpus": 2, "mem_limit": "2g", "deploy": {"resources": {"limits": {"cpus": "3", "memory": "2g"}}}}}})
        self.assertEqual(r["status"], "REVIEW_REQUIRED")
        self.assertIsNone(r["services"]["db"]["cpu_limit"])

    def test_inventory_rejects_replicas_and_external_volume(self):
        r = d.inventory({"services": {"db": {"image": d.PG_IMAGE, "cpus": 2, "mem_limit": "2g", "deploy": {"replicas": 2}}}, "volumes": {"data": {"external": True}}})
        self.assertEqual(r["status"], "REVIEW_REQUIRED")
        self.assertEqual(len(r["issues"]), 2)

    def test_prepare_forwards_selected_lock_to_source_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            checkout = root / "source"
            checkout.mkdir()
            seen = {}

            def capture(platform, path, lock_path=None):
                seen["lock_path"] = lock_path
                raise ValueError("stop after source verification")

            with patch.object(d, "verify_source", side_effect=capture):
                with self.assertRaises(ValueError):
                    d.prepare_ruxbase(checkout, root / "out", lock_path="selected.lock.json")
            self.assertEqual(seen["lock_path"], "selected.lock.json")

    def test_cli_prepare_forwards_source_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen = {}

            def capture(checkout, out, port, lock_path=None):
                seen["lock_path"] = lock_path
                return {"status": "PREPARED_NOT_STARTED"}

            argv = ["deployment.py", "prepare-ruxbase", "--checkout", tmp, "--out", tmp + "/o",
                    "--confirm-disposable", "--source-lock", "selected.lock.json"]
            with patch.object(d.sys, "argv", argv), patch.object(d, "prepare_ruxbase", side_effect=capture):
                self.assertEqual(d.main(), 0)
            self.assertEqual(seen["lock_path"], "selected.lock.json")


if __name__ == "__main__":
    unittest.main()
