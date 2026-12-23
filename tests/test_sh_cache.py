"""Cache listing, verification, pruning and the disk check, on a temporary cache."""
from collections import namedtuple
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from singlehost import cache, database, fixtures, proc, snapshot
from singlehost.proc import StackError

PASSWORD = "hunter2-very-private"
ADMIN_PASSWORD = "root-very-private"
CREDENTIALS = {"users": {"u1": {"email": "u@bench.invalid", "password": PASSWORD}},
               "superuser": {"email": "a@bench.invalid", "password": ADMIN_PASSWORD}}
Usage = namedtuple("Usage", "total used free")


def bound(posts=10000, **extra):
    return {"engine_revision": "a" * 40, "engine_tree": "b" * 40, "fixture_digest": str(posts),
            "scenarios": ["list"], **extra}


class CacheCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        lock = patch.object(proc, "HOST_LOCK", self.root / "lock")
        lock.start()
        self.addCleanup(lock.stop)

    def entry(self, posts=10000, bindings=None, extra=None):
        """Write an entry through snapshot.create, then add optional manifest fields."""
        bindings = bindings or bound(posts)
        state = {"tables": {"public.bench_posts": {"rows": posts, "sha256": "x"}},
                 "indexes": {}, "sequences": {}}
        with patch.object(database, "clear_temporary"), \
                patch.object(database, "content_state", return_value=state), \
                patch.object(database, "schema_digest", return_value="s"), \
                patch.object(database, "dump_to", lambda stack, path: path.write_bytes(b"dump")):
            path = snapshot.create(object(), self.home, bindings, CREDENTIALS).path
        if extra:
            self.reseal(path, extra)
        return path

    def reseal(self, path, changes):
        manifest = json.loads((path / snapshot.MANIFEST).read_text())
        manifest.pop("manifest_sha256")
        manifest.update(changes)
        manifest["manifest_sha256"] = fixtures.canonical_digest(manifest)
        (path / snapshot.MANIFEST).write_text(json.dumps(manifest))

    def leftover(self, name=".new-abc"):
        path = self.home / "snapshots" / name
        path.mkdir(parents=True)
        (path / snapshot.DUMP).write_bytes(b"partial")
        return path

    def statuses(self):
        return {e["key"]: e["status"] for e in cache.list_entries(self.home)}


class Listing(CacheCase):
    def test_empty_cache_has_no_entries(self):
        self.assertEqual(cache.list_entries(self.home), [])
        self.assertEqual(cache.verify(self.home), [])
        self.assertEqual(cache.prune(self.home), [])

    def test_valid_entry_is_described(self):
        path = self.entry()
        (entry,) = cache.list_entries(self.home)
        size = sum(p.stat().st_size for p in path.iterdir())
        self.assertEqual(
            {k: v for k, v in entry.items() if k != "created_unix"},
            {"key": path.name, "dataset": 10000, "revision": "a" * 40, "mode": "native",
             "scenarios": ["list"], "size_bytes": size, "status": "ok"})
        self.assertIsInstance(entry["created_unix"], int)

    def test_extra_manifest_fields_decide_mode_and_revision(self):
        self.entry(bindings=bound(seeding_mode="fast"),
                   extra={"seeded_by_revision": "c" * 40})
        (entry,) = cache.list_entries(self.home)
        self.assertEqual((entry["mode"], entry["revision"], entry["status"]),
                         ("fast", "c" * 40, "ok"))

    def test_changed_file_is_corrupt(self):
        path = self.entry()
        (path / snapshot.DUMP).write_bytes(b"dumpx")
        self.assertEqual(self.statuses(), {path.name: "corrupt"})

    def test_missing_file_is_corrupt(self):
        path = self.entry()
        (path / fixtures.USERS_FILE).unlink()
        self.assertEqual(self.statuses(), {path.name: "corrupt"})

    def test_unsealed_manifest_is_corrupt_and_its_values_are_not_reported(self):
        path = self.entry()
        manifest = json.loads((path / snapshot.MANIFEST).read_text())
        manifest["bindings"]["engine_revision"] = "/srv/private"
        (path / snapshot.MANIFEST).write_text(json.dumps(manifest))
        (entry,) = cache.list_entries(self.home)
        self.assertEqual((entry["status"], entry["revision"], entry["dataset"]),
                         ("corrupt", None, None))

    def test_unreadable_json_and_absent_manifest_are_corrupt(self):
        first, second = self.entry(10000), self.entry(25000)
        (first / snapshot.MANIFEST).write_text("{")
        (second / snapshot.MANIFEST).unlink()
        self.assertEqual(self.statuses(), {first.name: "corrupt", second.name: "corrupt"})

    def test_sealed_manifest_that_omits_the_dump_is_corrupt(self):
        path = self.entry()
        self.reseal(path, {"files": {}})
        self.assertEqual(self.statuses(), {path.name: "corrupt"})

    def test_listed_name_outside_the_entry_is_corrupt(self):
        path = self.entry()
        outside = self.root / "outside"
        outside.write_bytes(b"o")
        files = json.loads((path / snapshot.MANIFEST).read_text())["files"]
        self.reseal(path, {"files": {**files, str(outside): hashlib.sha256(b"o").hexdigest()}})
        self.assertEqual(self.statuses(), {path.name: "corrupt"})

    def test_temporary_sibling_is_incomplete(self):
        self.leftover()
        (entry,) = cache.list_entries(self.home)
        self.assertEqual((entry["key"], entry["status"], entry["dataset"], entry["size_bytes"]),
                         (".new-abc", "incomplete", None, 7))


class Privacy(CacheCase):
    def test_no_output_holds_credentials_or_absolute_paths(self):
        self.entry()
        self.leftover()
        broken = self.entry(25000)
        (broken / fixtures.SUPERUSER_FILE).write_text("changed")
        output = json.dumps([cache.list_entries(self.home), cache.inspect(self.home, 10000),
                             cache.verify(self.home), cache.prune(self.home)])
        for secret in (PASSWORD, ADMIN_PASSWORD, "@bench.invalid", str(self.root)):
            self.assertNotIn(secret, output)


class Selection(CacheCase):
    def test_inspect_returns_entries_of_one_size_with_bindings(self):
        path = self.entry(10000)
        self.entry(25000)
        (found,) = cache.inspect(self.home, 10000)
        self.assertEqual((found["key"], found["bindings"]), (path.name, bound(10000)))
        self.assertEqual(cache.inspect(self.home, 50000), [])

    def test_verify_reports_each_problem_and_filters_by_size(self):
        good, bad = self.entry(10000), self.entry(25000)
        (bad / snapshot.DUMP).write_bytes(b"other")
        self.leftover()
        results = {r["key"]: (r["ok"], r["problem"]) for r in cache.verify(self.home)}
        self.assertEqual(results[good.name], (True, None))
        self.assertEqual(results[bad.name], (False, f"digest mismatch ({snapshot.DUMP})"))
        self.assertEqual(results[".new-abc"], (False, "incomplete"))
        self.assertEqual([r["key"] for r in cache.verify(self.home, 25000)], [bad.name])


class Pruning(CacheCase):
    def test_default_is_a_dry_run(self):
        path = self.leftover()
        (result,) = cache.prune(self.home)
        self.assertEqual((result["key"], result["removed"]), (".new-abc", False))
        self.assertTrue(path.exists())

    def test_removes_incomplete_and_corrupt_but_never_valid(self):
        good, bad = self.entry(10000), self.entry(25000)
        (bad / snapshot.DUMP).write_bytes(b"other")
        partial = self.leftover()
        results = cache.prune(self.home, dry_run=False)
        self.assertEqual({r["key"] for r in results}, {bad.name, partial.name})
        self.assertTrue(all(r["removed"] for r in results))
        self.assertEqual(self.statuses(), {good.name: "ok"})

    def test_an_entry_that_cannot_be_read_is_kept(self):
        path = self.entry()
        with patch.object(cache, "file_digest", side_effect=PermissionError("/x")):
            self.assertEqual(self.statuses(), {path.name: "corrupt"})
            self.assertEqual(cache.prune(self.home, dry_run=False), [])
        self.assertTrue(path.exists())

    def test_refused_while_another_command_holds_the_host_lock(self):
        path = self.leftover()
        with proc.host_lock():
            with self.assertRaisesRegex(StackError, "active"):
                cache.prune(self.home, dry_run=False)
            self.assertEqual(len(cache.prune(self.home)), 1)
        self.assertTrue(path.exists())


class Invalidating(CacheCase):
    def test_one_named_entry_is_removed_only_when_applied(self):
        path = self.entry()
        self.assertFalse(cache.invalidate(self.home, path.name)[0]["removed"])
        self.assertTrue(path.exists())
        self.assertTrue(cache.invalidate(self.home, path.name, dry_run=False)[0]["removed"])
        self.assertFalse(path.exists())

    def test_the_base_and_its_prepared_entries_go_together(self):
        base = self.entry()
        derived = [self.entry(bindings=bound(scenarios=[name]), extra={"derived_from": base.name})
                   for name in ("expand", "create")]
        other = self.entry(25000)
        cache.invalidate(self.home, derived[0].name, dry_run=False)
        self.assertEqual([p.exists() for p in (base, *derived, other)], [False, False, False, True])

    def test_a_name_that_is_not_an_entry_is_refused(self):
        self.entry()
        for key in ("..", ".", "missing", "a/b", ""):
            with self.assertRaises(StackError):
                cache.invalidate(self.home, key, dry_run=False)


class Symlinks(CacheCase):
    def setUp(self):
        super().setUp()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "keep").write_bytes(b"k" * 1000)

    def test_link_inside_an_entry_is_not_followed(self):
        path = self.entry()
        dump = path / snapshot.DUMP
        target = self.outside / "dump"
        os.replace(dump, target)
        dump.symlink_to(target)
        (path / "extra").symlink_to(self.outside, target_is_directory=True)
        (entry,) = cache.list_entries(self.home)
        self.assertEqual(entry["status"], "corrupt")
        self.assertEqual(entry["size_bytes"], sum(
            p.lstat().st_size for p in path.iterdir() if not p.is_symlink()))
        cache.prune(self.home, dry_run=False)
        self.assertFalse(path.exists())
        self.assertTrue(target.exists() and (self.outside / "keep").exists())

    def test_linked_entry_is_refused_and_left_alone(self):
        (self.home / "snapshots").mkdir()
        link = self.home / "snapshots" / "linked"
        link.symlink_to(self.outside, target_is_directory=True)
        (entry,) = cache.list_entries(self.home)
        self.assertEqual((entry["status"], entry["size_bytes"]), ("corrupt", 0))
        self.assertEqual(cache.prune(self.home, dry_run=False), [])
        self.assertTrue(link.is_symlink() and (self.outside / "keep").exists())

    def test_linked_snapshot_root_is_refused(self):
        (self.home / "snapshots").symlink_to(self.outside, target_is_directory=True)
        for call in (cache.list_entries, cache.prune, cache.verify):
            with self.assertRaisesRegex(StackError, "symbolic link"):
                call(self.home)


class Disk(CacheCase):
    def test_enough_space_passes(self):
        with patch("shutil.disk_usage", return_value=Usage(0, 0, cache.estimated_bytes(10000))):
            cache.require_disk(self.home, 10000)

    def test_too_little_space_is_refused_without_a_path(self):
        free = cache.estimated_bytes(10000) - 1
        with patch("shutil.disk_usage", return_value=Usage(0, 0, free)):
            with self.assertRaisesRegex(StackError, "estimate") as caught:
                cache.require_disk(self.home, 10000)
        self.assertNotIn(str(self.root), str(caught.exception))

    def test_estimate_covers_the_measured_cache_and_grows_with_size(self):
        self.assertGreater(cache.estimated_bytes(10000), 260 * 1024 ** 2)
        self.assertGreater(cache.estimated_bytes(100000), cache.estimated_bytes(10000))

    def test_home_that_does_not_exist_yet_uses_its_parent(self):
        with patch("shutil.disk_usage", return_value=Usage(0, 0, 0)) as usage:
            with self.assertRaises(StackError):
                cache.require_disk(self.home / "a" / "b", 10000)
        usage.assert_called_once_with(self.home)


if __name__ == "__main__":
    unittest.main()
