"""Source resolution against real local git repositories. No network."""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sources
from singlehost import proc, source


def git(directory, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", "-C", str(directory), *args], check=True, env=env,
                          capture_output=True, text=True).stdout.strip()


class SourceCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / ".gitignore").write_text("ignored.go\n")
        (self.repo / "main.go").write_text("package main\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "one")
        self.commit = git(self.repo, "rev-parse", "HEAD")
        self.tree = git(self.repo, "rev-parse", "HEAD^{tree}")

    def lock(self, commit=None, tree=None):
        lock = sources.load_lock()
        lock["platforms"]["ruxbase"].update(commit=commit or self.commit, tree=tree or self.tree)
        path = self.root / "lock.json"
        path.write_text(json.dumps(lock))
        return str(path)

    def resolve(self, *args, **kwargs):
        return source.resolve(*args, home=self.home, checkout=str(self.repo), **kwargs)


class Resolve(SourceCase):
    def test_checkout_is_copied_without_ignored_files(self):
        (self.repo / "ignored.go").write_text("package evil\n")
        result = self.resolve()
        self.assertEqual((result["revision"], result["tree"]), (self.commit, self.tree))
        self.assertTrue((result["path"] / "main.go").is_file())
        self.assertFalse((result["path"] / "ignored.go").exists())
        self.assertFalse(result["locked"])

    def test_dirty_checkout_is_refused(self):
        (self.repo / "main.go").write_text("changed\n")
        with self.assertRaisesRegex(source.SourceError, "uncommitted"):
            self.resolve()

    def test_explicit_older_revision_is_fetched_from_the_checkout(self):
        (self.repo / "main.go").write_text("package main // two\n")
        git(self.repo, "commit", "-qam", "two")
        self.assertEqual(self.resolve(self.commit)["revision"], self.commit)

    def test_locked_revision_must_have_the_locked_tree(self):
        self.assertTrue(self.resolve(source_lock=self.lock())["locked"])
        with self.assertRaisesRegex(source.SourceError, "locked tree"):
            self.resolve(source_lock=self.lock(tree="0" * 40))

    def test_cached_revision_is_reused_without_fetching(self):
        self.resolve()
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return proc.execute(args, **kwargs)
        source.resolve(self.commit, home=self.home, runner=runner)
        self.assertFalse([c for c in calls if "fetch" in c])

    def test_tampered_cache_is_replaced(self):
        path = self.resolve()["path"]
        (path / "ignored.go").write_text("package evil\n")
        self.assertFalse((self.resolve(self.commit)["path"] / "ignored.go").exists())

    def test_checkout_revision_is_its_clean_head(self):
        self.assertEqual(source.checkout_revision(str(self.repo)), self.resolve()["revision"])

    def test_unknown_revision_fails_and_leaves_no_partial_checkout(self):
        with self.assertRaisesRegex(source.SourceError, "cannot fetch"):
            self.resolve("no-such-branch")
        self.assertEqual(list((self.home / "checkouts").iterdir()), [])

    def test_default_is_the_canonical_lock_over_https(self):
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 1 if "fetch" in args else 0, "", "")
        with self.assertRaises(source.SourceError):
            source.resolve(home=self.home, runner=runner)
        fetch = next(c for c in calls if "fetch" in c)
        pin = sources.load_lock()["platforms"]["ruxbase"]
        self.assertEqual(fetch[-2:], ["https://github.com/ruxbase/ruxbase.git", pin["commit"]])
        self.assertIn("--depth=1", fetch)


class Inputs(unittest.TestCase):
    def test_option_like_and_range_revisions_are_refused(self):
        for bad in ("--upload-pack=x", "a..b", "a b", "a:b", ""):
            with self.assertRaises(source.SourceError):
                source.validate_revision(bad)

    def test_postgres_override_must_be_digest_pinned(self):
        pinned = "postgres:18@sha256:" + "a" * 64
        self.assertEqual(source.postgres_image(pinned, "x"), pinned)
        self.assertEqual(source.postgres_image(None, pinned), pinned)
        with self.assertRaisesRegex(source.SourceError, "digest"):
            source.postgres_image("postgres:18", pinned)


class CacheHome(unittest.TestCase):
    def test_home_is_private_and_overridable(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {proc.HOME_ENV: tmp + "/cache"}):
                home = proc.cache_home()
            self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
            proc.write_private(home / "x", "secret")
            self.assertEqual(stat.S_IMODE((home / "x").stat().st_mode), 0o600)
        with patch.dict(os.environ, {proc.HOME_ENV: "relative"}):
            with self.assertRaises(proc.StackError):
                proc.cache_home()


if __name__ == "__main__":
    unittest.main()
