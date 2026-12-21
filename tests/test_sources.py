from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sources
from bench import RANKED


class SourceTests(unittest.TestCase):
    def test_scope(self):
        lock = sources.load_lock()
        self.assertEqual(set(lock["platforms"]), set(RANKED))
        self.assertEqual(lock["status"], "SOURCE_PINNED_IMAGES_PENDING")
        self.assertEqual(lock["platforms"]["supabase"]["ref"], "self-hosted/v0.8.6")
        self.assertTrue(all(p["image_digests"] is None for p in lock["platforms"].values()))
        self.assertNotIn("postgresql", lock["platforms"])

    def test_exact_checkout(self):
        e = sources.load_lock()["platforms"]["ruxbase"]
        with tempfile.TemporaryDirectory() as d:
            with patch.object(sources, "git", side_effect=[str(Path(d).resolve()), e["commit"], e["tree"], ""]):
                r = sources.verify_source("ruxbase", d)
                self.assertTrue(r["source_verified"])
                self.assertFalse(r["runtime_verified"])

    def test_wrong_commit_tree_or_dirty(self):
        e = sources.load_lock()["platforms"]["ruxbase"]
        with tempfile.TemporaryDirectory() as d:
            for commit, tree, dirty in (("0"*40, e["tree"], ""), (e["commit"], "0"*40, ""), (e["commit"], e["tree"], "?? file")):
                with self.subTest(commit=commit, tree=tree, dirty=dirty):
                    with patch.object(sources, "git", side_effect=[str(Path(d).resolve()), commit, tree, dirty]), self.assertRaises(ValueError):
                        sources.verify_source("ruxbase", d)


BASELINE_LOCK = sources.ROOT / "configs/vps-diagnostic/ruxbase-baseline.lock.json"
CANDIDATE_LOCK = sources.ROOT / "configs/vps-diagnostic/ruxbase-candidate.lock.json"
BASELINE = "8039d91a541a6ab12f137faba121420e360b11b1"
CANDIDATE = "181b8e483d6c8ca0fda30e272bb8a0e9f97cf1cf"


class SelectedRevisionTests(unittest.TestCase):
    def test_default_lock_stays_canonical(self):
        self.assertEqual(sources.load_lock()["platforms"]["ruxbase"]["commit"],
                         "45184bc3ee5eb05ea30e58bac8374c1bd958febf")

    def test_campaign_lock_selects_its_revision(self):
        self.assertEqual(sources.load_lock(BASELINE_LOCK)["platforms"]["ruxbase"]["commit"], BASELINE)
        self.assertEqual(sources.load_lock(CANDIDATE_LOCK)["platforms"]["ruxbase"]["commit"], CANDIDATE)

    def test_checkout_at_other_revision_is_refused_without_fallback(self):
        tree = sources.load_lock(BASELINE_LOCK)["platforms"]["ruxbase"]["tree"]
        with tempfile.TemporaryDirectory() as d:
            with patch.object(sources, "git", side_effect=[str(Path(d).resolve()), CANDIDATE, tree, ""]), \
                    self.assertRaises(ValueError):
                sources.verify_source("ruxbase", d, BASELINE_LOCK)

    def test_campaign_locks_keep_other_platform_pins(self):
        canonical = sources.load_lock()["platforms"]
        for lock in (BASELINE_LOCK, CANDIDATE_LOCK):
            selected = sources.load_lock(lock)["platforms"]
            for name in canonical:
                if name != "ruxbase":
                    self.assertEqual(selected[name], canonical[name])

    def test_cli_accepts_selected_lock(self):
        with patch.object(sources, "git", side_effect=[]), tempfile.TemporaryDirectory() as d:
            with patch.object(sources.sys, "argv", ["sources.py", "verify", "--platform", "ruxbase",
                                                    "--checkout", d, "--lock", str(BASELINE_LOCK)]), \
                    patch.object(sources, "verify_source", return_value={"ok": True}) as verify:
                self.assertEqual(sources.main(), 0)
            verify.assert_called_once_with("ruxbase", d, str(BASELINE_LOCK))


if __name__ == "__main__":
    unittest.main()
