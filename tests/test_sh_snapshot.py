"""Snapshot bindings, corruption, restore verification and template reset with a fake server."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from singlehost import database, preparation, snapshot
from singlehost.proc import StackError
from singlehost.topology import Variant

SOURCE = {"revision": "a" * 40, "tree": "b" * 40}
CREDENTIALS = {"users": {"u1": {"email": "e", "password": "p"}},
               "superuser": {"email": "a", "password": "p"}}


def state(title="t"):
    return {"tables": {"public.bench_posts": {"rows": 1, "sha256": title}},
            "indexes": {"public.i": "CREATE INDEX i"}, "sequences": {"public.s": [1, 1]},
            "roles": {}, "members": {}}


class FakeStack:
    """Databases are plain names mapped to a content state."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.secrets_dir = self.directory
        self.settings = {"postgres_image": "pg@sha256:1"}
        self.log, self.slots, self.tables = [], 0, state()

    def runner(self, args, **kwargs):
        import subprocess
        self.log.append("copy")
        if ":" not in args[-1]:
            Path(args[-1]).write_bytes(b"dump")
        return subprocess.CompletedProcess(args, 0, "", "")

    def container(self, service):
        return "c" * 64

    def exec(self, service, *command, **kwargs):
        self.log.append(command[0])
        return "-- Dumped by x\n\\restrict abc\nCREATE TABLE a ();\n" if "--schema-only" in command else ""

    def psql(self, sql, *, database="ruxbase", timeout=0):
        self.log.append(sql.strip().split("\n")[0])
        return "0\n" if "count(*) FROM pg_replication_slots" in sql else ""

    def stop_app(self):
        self.log.append("stop")

    def start_app(self, variant=None):
        self.log.append("start")


class SnapshotCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        self.stack = FakeStack(tmp.name)
        reader = patch.object(database, "content_state", lambda stack, *a: stack.tables)
        reader.start()
        self.addCleanup(reader.stop)
        self.bound = self.bindings()

    def bindings(self, **changes):
        values = {"source": SOURCE, "postgres_image": "pg@sha256:1", "postgres_version": "18.7",
                  "fixture_digest": "f", "scenarios": ["list"], **changes}
        return snapshot.bindings(**values)

    def create(self):
        return snapshot.create(self.stack, self.home, self.bound, CREDENTIALS)


class Store(SnapshotCase):
    def test_round_trip(self):
        created = self.create()
        loaded = snapshot.load(self.home, self.bound)
        self.assertEqual(loaded, created)
        self.assertEqual(loaded.users, CREDENTIALS["users"])

    def test_absent_snapshot_is_none(self):
        self.assertIsNone(snapshot.load(self.home, self.bound))

    def test_every_binding_changes_the_key(self):
        keys = {snapshot.key_of(b) for b in (
            self.bound, self.bindings(source={**SOURCE, "tree": "c" * 40}),
            self.bindings(source={**SOURCE, "revision": "c" * 40}),
            self.bindings(postgres_version="18.8"), self.bindings(postgres_image="pg@sha256:2"),
            self.bindings(fixture_digest="g"), self.bindings(scenarios=[]),
            self.bindings(contract="c" * 64), self.bindings(contract="c" * 64, mode="fast"))}
        self.assertEqual(len(keys), 9)

    def test_scenario_order_does_not_matter(self):
        self.assertEqual(self.bindings(scenarios=["a", "b"]), self.bindings(scenarios=["b", "a"]))

    def test_corrupted_files_are_rejected_with_a_remedy(self):
        path = self.create().path
        for name in (snapshot.DUMP, "users.json"):
            original = (path / name).read_bytes()
            (path / name).write_bytes(original + b"x")
            with self.assertRaisesRegex(snapshot.SnapshotError, f"corrupted.*{name}.*delete"):
                snapshot.load(self.home, self.bound)
            (path / name).write_bytes(original)

    def test_edited_manifest_is_rejected(self):
        path = self.create().path / snapshot.MANIFEST
        manifest = json.loads(path.read_text())
        manifest["state"]["tables"]["public.bench_posts"]["rows"] = 2
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(snapshot.SnapshotError, "corrupted"):
            snapshot.load(self.home, self.bound)

    def test_other_bindings_under_the_same_key_are_rejected(self):
        self.create()
        with patch.object(snapshot, "key_of", return_value=snapshot.key_of(self.bound)):
            with self.assertRaisesRegex(snapshot.SnapshotError, "postgres_version"):
                snapshot.load(self.home, self.bindings(postgres_version="19"))

    def test_missing_file_is_rejected(self):
        (self.create().path / snapshot.DUMP).unlink()
        with self.assertRaisesRegex(snapshot.SnapshotError, "incomplete"):
            snapshot.load(self.home, self.bound)

    def test_realtime_journal_is_cleared_before_the_state_is_recorded(self):
        # Its rows order by transaction id. In the next cluster those ids lie in the future, and
        # the engine makes a later patch of the same record wait 2 s for one of them.
        statements = []
        with patch.object(self.stack, "psql", create=True,
                          side_effect=lambda sql, **kwargs: statements.append(sql) or ""), \
                patch.object(database, "content_state",
                             side_effect=lambda *a: statements.append("STATE") or state()):
            self.create()
        cleared = "\n".join(statements[:statements.index("STATE")])
        for table in ("_realtime_events", "_realtime_replay_gaps"):
            self.assertIn(f"'{table}'", cleared)

    def test_failed_dump_leaves_nothing_behind(self):
        with patch.object(database, "dump_to", side_effect=StackError("x")):
            with self.assertRaises(StackError):
                self.create()
        self.assertEqual(list((self.home / "snapshots").iterdir()), [])


class Restore(SnapshotCase):
    def test_same_row_count_with_other_content_is_rejected(self):
        created = self.create()
        self.stack.tables = state("changed")
        with self.assertRaisesRegex(StackError, "tables:public.bench_posts"):
            snapshot.restore(self.stack, created)

    def test_other_schema_is_rejected(self):
        created = self.create()
        with patch.object(database, "schema_digest", return_value="0"):
            with self.assertRaisesRegex(StackError, "schema"):
                snapshot.restore(self.stack, created)

    def test_index_and_sequence_differences_are_named(self):
        other = {**state(), "indexes": {}, "sequences": {"public.s": [2, 1]}}
        self.assertEqual(database.differences(state(), other),
                         ["indexes:public.i", "sequences:public.s"])

    def test_schema_normalisation_drops_only_volatile_lines(self):
        first = "-- Dumped 1\n\\restrict a\nCREATE TABLE a ();\n\\unrestrict a\n"
        second = "-- Dumped 2\n\\restrict b\n\nCREATE TABLE a ();\n\\unrestrict b\n"
        self.assertEqual(database.normalized_schema(first), database.normalized_schema(second))
        self.assertNotEqual(database.normalized_schema(first),
                            database.normalized_schema(first.replace("a ()", "b ()")))

    def test_roles_are_created_in_their_original_order(self):
        roles = {name: {"name": name, "plain": True, "inherit": False, "position": position}
                 for name, position in (("a", 2), ("b", 1))}
        with patch.object(self.stack, "psql", return_value="", create=True) as psql:
            database.create_roles(self.stack, {"roles": roles, "members": {}})
        self.assertEqual(psql.call_args.args[0].split()[2], "b")

    def test_missing_roles_are_created_but_never_privileged_ones(self):
        role = {"name": "ruxbase_api", "plain": True, "inherit": False, "position": 2}
        database.create_roles(self.stack, {"roles": {"ruxbase_api": role}, "members": {}})
        self.assertIn("CREATE ROLE ruxbase_api NOLOGIN NOINHERIT;", self.stack.log)
        for bad in ({**role, "plain": False}, {**role, "name": "x; DROP"}):
            with self.assertRaises(StackError):
                database.create_roles(self.stack, {"roles": {bad["name"]: bad}, "members": {}})


class Reset(SnapshotCase):
    def test_slots_are_dropped_before_the_database(self):
        database.reset(self.stack, "rbsh_template_single", state())
        log = "\n".join(self.stack.log)
        self.assertLess(log.index("pg_drop_replication_slot"), log.index("DROP DATABASE"))
        self.assertTrue(self.stack.log[-1].startswith("CHECKPOINT"))

    def test_template_clones_copy_files_instead_of_logging_every_page(self):
        with patch.object(self.stack, "psql", return_value="0\n", create=True) as psql:
            database.recreate(self.stack, "rbsh_template_single")
        self.assertIn("TEMPLATE rbsh_template_single STRATEGY = FILE_COPY;",
                      psql.call_args.args[0])

    def test_unexpected_content_after_reset_is_refused(self):
        with self.assertRaisesRegex(StackError, "reset database"):
            database.reset(self.stack, "rbsh_template_single", state("other"))

    def test_busy_slot_times_out(self):
        clock = type("Clock", (), {"now": 0, "monotonic": lambda self: self.now,
                                   "sleep": lambda self, s: setattr(self, "now", self.now + 10)})()
        with patch.object(self.stack, "psql", return_value="1\n", create=True):
            with self.assertRaisesRegex(StackError, "slot"):
                database.drop_slots(self.stack, clock)

    def test_only_own_template_names_are_accepted(self):
        with self.assertRaises(StackError):
            database.recreate(self.stack, "postgres")


def lookup(mode, contract="c" * 64, source=SOURCE):
    common = {"source": source, "postgres_image": "pg@sha256:1", "postgres_version": "18.7",
              "fixture_digest": "f"}
    return preparation.Lookup(mode, common, contract, source["revision"])


class Choosing(SnapshotCase):
    def choose(self, arms=None, posts=10000, **seeding):
        arms = arms or [{m: lookup(m) for m in ("native", "fast")}]
        return preparation.choose_mode(self.home, arms, ["list"], preparation.Seeding(**seeding),
                                       posts)

    PROVEN = ("c" * 64,)

    def keep(self, bound, **more):
        return snapshot.create(self.stack, self.home, bound, CREDENTIALS, "a" * 40, **more)

    def test_fast_is_used_only_for_a_proven_contract(self):
        self.assertEqual(self.choose()[0], "native")
        self.assertEqual(self.choose(proven_contracts=self.PROVEN)[0], "fast")
        with self.assertRaisesRegex(StackError, "not proven"):
            self.choose(requested="fast")

    def test_cached_fast_data_stops_being_used_when_the_proof_is_withdrawn(self):
        self.keep(lookup("fast").bound([]))
        self.assertEqual(self.choose(proven_contracts=self.PROVEN, requested="cached")[0], "fast")
        with self.assertRaisesRegex(StackError, "cached"):
            self.choose(requested="cached")
        self.assertEqual(self.choose()[0], "native")

    def test_a_large_seed_never_starts_by_itself(self):
        with self.assertRaisesRegex(StackError, "--mode native"):
            self.choose(posts=100000)
        with self.assertRaisesRegex(StackError, "--mode fast"):
            self.choose(posts=1000000, proven_contracts=self.PROVEN)
        self.assertEqual(self.choose(posts=100000, requested="native")[0], "native")

    def test_cached_only_never_seeds(self):
        with self.assertRaisesRegex(StackError, "no verified cached"):
            self.choose(requested="cached")
        self.keep(lookup("native").bound([]))
        self.assertEqual(self.choose(requested="cached"),
                         ("native", "a verified cached dataset serves every revision"))

    def test_another_revision_reuses_data_only_with_the_same_contract(self):
        self.keep(lookup("native").bound([]))
        other = {"revision": "d" * 40, "tree": "e" * 40}
        for contract, served in (("c" * 64, True), ("9" * 64, False)):
            arms = [{m: lookup(m, contract, other) for m in ("native", "fast")}]
            self.assertEqual(preparation.has_base(self.home, arms[0]["native"]), served)

    def test_a_snapshot_from_before_contracts_is_not_reused(self):
        self.keep(self.bindings(scenarios=[]))
        self.assertFalse(preparation.has_base(self.home, lookup("native")))

    def test_arms_of_a_comparison_never_mix_modes(self):
        self.keep(lookup("native").bound([]))
        arms = [{m: lookup(m) for m in ("native", "fast")},
                {m: lookup(m, "9" * 64, {"revision": "d" * 40, "tree": "e" * 40})
                 for m in ("native", "fast")}]
        self.assertEqual(self.choose(arms, proven_contracts=self.PROVEN)[0], "native")
        with self.assertRaisesRegex(StackError, "cached"):
            self.choose(arms, requested="cached")


class Preparation(SnapshotCase):
    def prepare(self, scenarios=("list",)):
        arm = preparation.Arm("single", SOURCE, Variant("app"), None, "rbsh_template_single")
        with patch.object(preparation.provisioning, "provision", side_effect=self.provision), \
                patch.object(preparation.fixtures, "prepare", side_effect=self.scenario):
            return preparation.prepare_arm(
                self.stack, arm, manifest={"post_count": 200, "seed": 42},
                scenarios=list(scenarios), home=self.home, lookup=lookup("native"),
                seeding=preparation.Seeding())

    def setUp(self):
        super().setUp()
        self.provisioned, self.prepared = 0, 0

    def provision(self, *args):
        self.provisioned += 1
        return CREDENTIALS

    def scenario(self, *args):
        self.prepared += 1

    def test_prepared_data_keeps_the_revision_that_seeded_it(self):
        first = self.prepare(["list"])
        other = {"revision": "d" * 40, "tree": "e" * 40}
        with patch.object(preparation.provisioning, "provision") as seed, \
                patch.object(preparation.fixtures, "prepare", side_effect=self.scenario):
            arm = preparation.Arm("single", other, Variant("app"), None, "rbsh_template_single")
            second = preparation.prepare_arm(
                self.stack, arm, manifest={"post_count": 200, "seed": 42}, scenarios=["create"],
                home=self.home, lookup=lookup("native", source=other),
                seeding=preparation.Seeding())
        seed.assert_not_called()
        self.assertEqual(second.seeding["seeded_by_revision"], SOURCE["revision"])
        self.assertEqual(second.snapshot.manifest["derived_from"],
                         first.snapshot.manifest["derived_from"])

    def test_second_run_reuses_and_other_scenarios_do_not_reseed(self):
        self.assertFalse(self.prepare().reused)
        self.assertTrue(self.prepare().reused)
        self.assertFalse(self.prepare(["sort"]).reused)
        self.assertEqual((self.provisioned, self.prepared), (1, 2))

    def test_a_hit_reports_the_work_it_avoided(self):
        first, again = self.prepare(), self.prepare()
        other = self.prepare(["sort"])
        self.assertEqual(first.seeding["time_saved_seconds"], 0.0)
        cost = again.snapshot.manifest["cost_seconds"]
        self.assertEqual(sorted(cost), ["prepare", "seed"])
        self.assertEqual(again.seeding["time_saved_seconds"], round(sum(cost.values()), 1))
        self.assertEqual(other.seeding["time_saved_seconds"], cost["seed"])

    def test_application_is_stopped_before_the_restore(self):
        self.prepare()
        self.stack.log.clear()
        self.prepare()
        self.assertEqual(self.stack.log[0], "stop")
        self.assertNotIn("start", self.stack.log)

    def test_variants(self):
        arm = preparation.Arm("single", SOURCE, Variant("app"), "goext", "rbsh_template_single")
        self.assertEqual(arm.variant_for({"app": "stock", "scenario": "list"}), Variant("app"))
        self.assertTrue(arm.variant_for({"app": "stock", "scenario": "ext_js_route"}).js_hooks)
        self.assertTrue(arm.variant_for({"app": "stock", "scenario": "rules_rls"}).strict_rls)
        self.assertEqual(arm.variant_for({"app": "goext", "scenario": "ext_go_hook"}).image, "goext")

class ContentState(unittest.TestCase):
    OUTPUT = "\n".join([
        "::tables", json.dumps({"table": "public.a", "rows": 1, "sha256": "x"}),
        "::indexes", json.dumps({"name": "public.i", "definition": "CREATE INDEX i", "valid": True}),
        "::sequences", json.dumps({"name": "public.s", "last_value": 3, "increment": 1}),
        "::roles", json.dumps({"name": "r", "plain": True, "inherit": False, "position": 1}),
        "::members", ""])

    def test_one_round_trip_reads_every_section(self):
        stack = FakeStack(".")
        with patch.object(stack, "psql", create=True, return_value=self.OUTPUT) as psql:
            result = database.content_state(stack)
        self.assertEqual(psql.call_count, 1)
        self.assertEqual(result["tables"], {"public.a": {"rows": 1, "sha256": "x"}})
        self.assertEqual(result["sequences"], {"public.s": [3, 1]})
        self.assertEqual(result["members"], {})

    def test_a_missing_section_is_refused(self):
        stack = FakeStack(".")
        with patch.object(stack, "psql", create=True, return_value=self.OUTPUT.replace("::roles", "")):
            with self.assertRaises(StackError):
                database.content_state(stack)


if __name__ == "__main__":
    unittest.main()
