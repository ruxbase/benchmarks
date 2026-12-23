"""Native and fast seeding against the research seeder, on a real engine. Needs local Docker.

Skipped unless asked for, because it builds the engine and seeds it several times:

    RUXBENCH_HOME=/absolute/scratch RUXBENCH_EQUIVALENCE_SOURCE=/absolute/engine/checkout \
        python3 -m unittest -v tests.test_sh_seeding_equivalence

RUXBENCH_SEED_MEASURE="1/25,4/100" also times those native workers/batch combinations.
The report is written to $RUXBENCH_HOME/seeding-equivalence.json. It holds column and table
names only, never stored values.
"""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest

from singlehost import (compat, database, fixtures, images, profiles, seeding, source, topology)
from singlehost.proc import StackError, cache_home, write_private_json
import seed_ruxbase

sys.path.insert(0, str(Path(__file__).parent))
import seeding_semantics  # noqa: E402

SOURCE_ENV = "RUXBENCH_EQUIVALENCE_SOURCE"
MEASURE_ENV = "RUXBENCH_SEED_MEASURE"
POSTS = 10000
REPORT = "seeding-equivalence.json"
LOG_TABLE = "_aux._logs"
TABLE_NAMES_SQL = f"""
SELECT format('%I.%I', n.nspname, c.relname) FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND {database.USER_SCHEMA} ORDER BY 1
"""


def table_rows(stack) -> dict[str, list[dict]]:
    """Every user table's rows, ordered by id (or content) so that two runs pair up."""
    result = {}
    for table in stack.psql(TABLE_NAMES_SQL).split():
        lines = stack.psql(f"SELECT to_jsonb(t) FROM ONLY {table} AS t;", timeout=600)
        rows = [json.loads(line) for line in lines.split("\n") if line.strip()]
        # Auth origins have random ids; who they belong to is what pairs them across runs.
        keys = ("collectionRef", "recordRef") if "_authOrigins" in table else ("id",)
        result[table] = sorted(rows, key=lambda r: ([str(r.get(k, "")) for k in keys],
                                                    json.dumps(r, sort_keys=True)))
    return result


def differing_paths(a, b, path: str) -> set[str]:
    """Names of the columns, or keys inside JSON values, that differ."""
    if a == b:
        return set()
    a, b = (_decoded(a), _decoded(b))
    if isinstance(a, dict) and isinstance(b, dict):
        return set().union(*(differing_paths(a.get(k), b.get(k), f"{path}.{k}")
                             for k in a.keys() | b.keys()))
    return {path}


def _decoded(value):
    if isinstance(value, str) and value.startswith("{"):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def differing_columns(left: list[dict], right: list[dict]) -> list[str]:
    if len(left) != len(right):
        return [f"ROW_COUNT {len(left)} != {len(right)}"]
    # Key/value tables (the engine's parameters) are named per row, to show which one differs.
    def named(row: dict, column: str) -> str:
        return f"{row['id']}.{column}" if "value" in row else column

    return sorted(set().union(*(differing_paths(a.get(c), b.get(c), named(a, c))
                                for a, b in zip(left, right) for c in a.keys() | b.keys())))


def only_request_logs(*runs: list[dict]) -> bool:
    """The engine logs HTTP requests; fewer requests leave fewer rows, not less data."""
    return all(isinstance(row.get("data"), dict) and row["data"].get("type") == "request"
               for rows in runs for row in rows)


def same_shape(left: list[dict], right: list[dict]) -> bool:
    """A random column may differ in value, never in kind: an empty or wrong value is a gap."""
    def shapes(rows: list[dict]) -> list[str]:
        return sorted(json.dumps(compat.normalize(row), sort_keys=True) for row in rows)
    return shapes(left) == shapes(right)


def compare(reference: dict, native: dict, fast: dict) -> dict:
    """Per table: what native and fast differ in from the reference run. A fast difference is
    inherent only when the native run differs from the reference in the same place."""
    report = {}
    for table in sorted(reference["rows"].keys() | native["rows"].keys() | fast["rows"].keys()):
        base, second, third = (run["rows"].get(table, []) for run in (reference, native, fast))
        by_native = differing_columns(base, second)
        by_fast = differing_columns(base, third)
        if table == LOG_TABLE and only_request_logs(base, second, third):
            verdict = "REQUEST_LOG"
        elif set(by_fast) - set(by_native) or (by_fast and not same_shape(base, third)):
            verdict = "GAP"
        else:
            verdict = "INHERENT" if by_fast else "IDENTICAL"
        report[table] = {"rows": [len(base), len(second), len(third)],
                         "native_differs": by_native, "fast_differs": by_fast, "verdict": verdict}
    return report


class Bench:
    def __init__(self, checkout: Path, home: Path) -> None:
        self.home = home
        commit = source.checkout_revision(str(checkout))
        config = profiles.load_config()
        project = topology.new_project()
        self.project = project
        self.stack = topology.create_stack(
            home, project=project, loadgen_image=f"{project}-loadgen:local",
            postgres_image=config["images"]["postgres"],
            resources=config["resource_profiles"]["dev"])
        images.pull(config["images"]["postgres"])
        images.build_loadgen(project)
        app = images.build_app(project, {"path": checkout, "revision": commit})
        self.revision = commit
        self.variant = topology.Variant(app)
        self.manifest = fixtures.build_manifest(POSTS)
        self.stack.start_services(self.variant)

    def seed(self, config: seeding.SeedConfig | None) -> dict:
        """One seed into an empty database; None is the research seeder through fixtures."""
        self.stack.stop_app()
        database.recreate(self.stack, "template0")
        self.stack.start_app(self.variant)
        with tempfile.TemporaryDirectory(dir=self.stack.directory) as work:
            started = time.monotonic()
            if config is None:
                result = fixtures.provision(self.stack, self.manifest, Path(work))
            else:
                result = seeding.provision(self.stack, self.manifest, Path(work), config)
            seconds = time.monotonic() - started
        self.stack.stop_app()
        database.clear_temporary(self.stack)
        return {**result, "seconds": round(seconds, 1)}

    def semantics(self, seeded: dict) -> dict:
        """What an application sees on the database in place, without and with strict RLS."""
        found = {}
        for label, strict, probe in (("standard", False, seeding_semantics.probe),
                                     ("strict_rls", True, seeding_semantics.probe_strict)):
            variant = topology.Variant(self.variant.image, strict_rls=strict)
            self.stack.start_app(variant)
            found[label] = probe(self.stack, seeded, self.manifest)
            self.stack.stop_app()
        return found

    def capture(self) -> dict:
        return {"state": database.content_state(self.stack),
                "schema": database.schema_digest(self.stack), "rows": table_rows(self.stack)}


class Equivalence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        checkout = os.environ.get(SOURCE_ENV)
        if not checkout or not shutil.which("docker"):
            raise unittest.SkipTest(f"set {SOURCE_ENV} and have Docker to run this")
        cls.bench = Bench(Path(checkout), cache_home())
        cls.addClassCleanup(cls.remove)
        cls.report = {"revision": cls.bench.revision, "posts": POSTS, "measurements": [],
                      # What configs/single-host.json lists in fast_seed_contracts once this passes.
                      "contract": compat.probe(cls.bench.stack, cls.bench.variant)}

    @classmethod
    def remove(cls):
        from singlehost import cleanup
        cleanup.remove_project(cls.bench.project, home=cls.bench.home)

    def record(self, label: str, result: dict) -> None:
        stats = result.get("stats", {})
        records = self.bench.manifest["total_rows"]
        self.report["measurements"].append(
            {"run": label, "seconds": result["seconds"],
             "records_per_second": stats.get("records_per_second"),
             "end_to_end_records_per_second": round(records / result["seconds"], 1),
             "timings": stats.get("timings")})
        write_private_json(self.bench.home / REPORT, self.report)

    def run_and_capture(self, label: str, config, *, then_use: bool = True):
        result = self.bench.seed(config)
        self.record(label, result)
        captured = self.bench.capture()
        if then_use:
            captured["semantics"] = self.bench.semantics(result)
        return captured, result

    def test_native_and_fast_match_the_research_seeder(self):
        reference, _ = self.run_and_capture("research seeder", None)
        native, _ = self.run_and_capture("native 4/100", seeding.SeedConfig("native", 4, 100))
        fast, seeded = self.run_and_capture("fast 4/100", seeding.SeedConfig("fast", 4, 100),
                                            then_use=False)
        tables = compare(reference, native, fast)
        objects = {f"{label} {kind}": {
            name: [reference["state"][kind].get(name), run["state"][kind].get(name)]
            for name in reference["state"][kind].keys() | run["state"][kind].keys()
            if reference["state"][kind].get(name) != run["state"][kind].get(name)}
            for label, run in (("native", native), ("fast", fast))
            for kind in ("indexes", "sequences", "roles", "members")}
        self.report.update(tables=tables, differing_objects=objects, schema_equal={
            "native": reference["schema"] == native["schema"],
            "fast": reference["schema"] == fast["schema"]})
        self.use_the_application(seeded)  # On the fast data as seeded.
        fast["semantics"] = self.bench.semantics(seeded)
        same = {label: reference["semantics"] == run["semantics"]
                for label, run in (("native", native), ("fast", fast))}
        self.report["semantics"] = {"checks": {k: sorted(v) for k, v in fast["semantics"].items()},
                                    "equal_to_research_seeder": same}
        write_private_json(self.bench.home / REPORT, self.report)
        self.assertEqual(reference["schema"], native["schema"])
        self.assertEqual(reference["schema"], fast["schema"])
        self.assertEqual(same, {"native": True, "fast": True})
        self.assertEqual({k: v for k, v in objects.items() if v}, {})
        self.assertEqual([t for t, r in tables.items() if r["verdict"] == "GAP"], [])
        self.measure()

    def use_the_application(self, seeded: dict) -> None:
        """Against the fast-seeded database, which is still in place."""
        stack = self.bench.stack
        stack.start_app(self.bench.variant)
        client = seed_ruxbase.Client(stack.app_port(), 120)
        admin = seed_ruxbase.auth(client, "_superusers", seeded["superuser"]["email"],
                                  seeded["superuser"]["password"])
        first, second = (seeded["users"][f"u{index:014x}"] for index in (0, 2))
        own = seed_ruxbase.auth(client, "bench_users", first["email"], first["password"])
        other = seed_ruxbase.auth(client, "bench_users", second["email"], second["password"])
        posts = seed_ruxbase.path_for("posts")
        record = {**next(seed_ruxbase.expected_rows("posts", self.bench.manifest)),
                  "id": "p" + "e" * 14, "title": "created after fast seeding"}
        path = f"{posts}/{record['id']}"
        listed = seed_ruxbase.ok(client, "GET", posts + "?perPage=5", own)
        self.assertEqual(listed["totalItems"], POSTS // 100)
        comment = next(seed_ruxbase.expected_rows("comments", self.bench.manifest))
        comment_path = f"{seed_ruxbase.path_for('comments')}/{comment['id']}"
        read = seed_ruxbase.ok(client, "GET", comment_path + "?expand=post_id", own)
        self.assertEqual(read["expand"]["post_id"]["id"], comment["post_id"])
        seed_ruxbase.denied(client, "GET", comment_path, other)
        seed_ruxbase.denied(client, "POST", posts, own, record)
        seed_ruxbase.ok(client, "POST", posts, admin, record)
        self.assertEqual(seed_ruxbase.ok(client, "GET", path, own)["title"], record["title"])
        seed_ruxbase.denied(client, "GET", path, other)
        seed_ruxbase.denied(client, "PATCH", path, other, {"title": "intruder"})
        self.assertEqual(seed_ruxbase.ok(client, "PATCH", path, own, {"title": "new"})["title"],
                         "new")
        seed_ruxbase.denied(client, "DELETE", path, own)
        for target in (path, comment_path):
            status, _ = client.request("DELETE", target, admin)
            self.assertEqual(status, 204)
            seed_ruxbase.denied(client, "GET", target, admin)
        stack.stop_app()
        self.report["api_use_of_fast_seed"] = "PASS"

    def measure(self) -> None:
        for combination in filter(None, os.environ.get(MEASURE_ENV, "").split(",")):
            workers, batch = (int(part) for part in combination.split("/"))
            label = f"native {workers}/{batch}"
            try:
                self.record(label, self.bench.seed(seeding.SeedConfig("native", workers, batch)))
            except StackError as exc:  # One refused combination must not hide the others.
                self.report["measurements"].append({"run": label, "failed": str(exc)})
                write_private_json(self.bench.home / REPORT, self.report)


if __name__ == "__main__":
    unittest.main()
