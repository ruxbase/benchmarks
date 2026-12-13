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


if __name__ == "__main__":
    unittest.main()
