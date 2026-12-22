"""Concurrent native and COPY seeding against a protocol double. No Docker, no network."""
import http.client
import io
import json
import re
import threading
import unittest
from unittest.mock import patch

import dataset
from singlehost import fixtures, seeding, seeding_db, seeding_native
from tests.test_sh_fixtures import SettingsClient, TempCase

POSTS = 200
SMALL = {"dataset_rows": {"small": POSTS}}


class Engine(SettingsClient):
    """One shared in-memory application; every client talks to it under one lock."""

    def __init__(self):
        super().__init__()
        self.lock = threading.RLock()
        self.batches = []  # (table, size) of every batch received
        self.patches = []
        self.faults = []  # "lost_reply", "dropped", "rejected", "wrong_id", "partial"
        self.fault_table = None

    def request(self, method, path, token=None, body=None):
        with self.lock:
            if path == "/api/settings" and method == "PATCH":
                self.patches.append(dict(body["batch"]))
            if path == "/api/batch":
                return self.batch_request(method, path, token, body)
            return super().request(method, path, token, body)

    def batch_request(self, method, path, token, body):
        items = body["requests"]
        table = items[0]["url"].split("/")[3]
        self.batches.append((table, len(items)))
        fault = None
        if self.faults and table == self.fault_table:
            fault = self.faults.pop(0)
        if fault == "dropped":
            raise ConnectionResetError("dropped before commit")
        if fault == "rejected":
            return 400, None
        ids = [item["body"]["id"] for item in items]
        stored = set(self.records.get(table, {}))
        if stored & set(ids):
            return 400, None  # The primary key refuses a second insert.
        if fault == "partial":
            super().request(method, path, token, {"requests": items[:1]})
            raise TimeoutError("partial")
        status, result = super().request(method, path, token, body)
        if fault == "lost_reply":
            raise http.client.RemoteDisconnected("committed, reply lost")
        if fault == "wrong_id":
            result[0]["body"]["id"] = "p" + "f" * 14
        return status, result


class Stack:
    """psql answers from the engine's records, as the real database would."""

    def __init__(self, engine, columns=None):
        self.engine, self.columns, self.copied = engine, columns or {}, []

    def upsert_superuser(self, email, password):
        self.exposed = password

    def app_port(self):
        return 18090

    def container(self, service):
        return "c" * 64

    def psql(self, sql, **_):
        with self.engine.lock:
            table = re.search(r"(?:public\.|table_name = ')(bench_[a-z]+)", sql).group(1)
            if "information_schema" in sql:
                columns = self.columns.get(table) or list(
                    next(dataset.rows(table.removeprefix("bench_"), POSTS, 42)))
                return "\n".join(columns)
            rows = sorted(self.engine.records.get(table, {}).values(), key=lambda r: r["id"])
            if " IN (" in sql:
                wanted = set(re.findall(r"'([^']+)'", sql.split(" IN (", 1)[1]))
                return "\n".join(r["id"] for r in rows if r["id"] in wanted)
            after = re.search(r"id > '([^']*)'", sql).group(1)
            limit = int(re.search(r"LIMIT (\d+)", sql).group(1))
            names = list(next(dataset.rows(table.removeprefix("bench_"), POSTS, 42)))
            page = [r for r in rows if r["id"] > after][:limit]
            return "\n".join(json.dumps({k: r[k] for k in names}) for r in page)


def unescape(text):
    return re.sub(r"\\(.)", lambda m: {"t": "\t", "n": "\n", "r": "\r"}.get(m[1], m[1]), text)


class Psql:
    """Stands in for `docker exec -i ... psql`: applies the script only if it commits."""

    def __init__(self, engine, returncode=0):
        self.engine, self.returncode_wanted = engine, returncode
        self.commands, self.scripts = [], []

    def __call__(self, command, stdin=None, stdout=None, stderr=None):
        self.commands.append(command)
        self.buffer, self.stdin, self.returncode = io.BytesIO(), self, None
        return self

    def write(self, data):
        self.buffer.write(data)

    def close(self):
        if self.returncode is not None:
            return
        script = self.buffer.getvalue().decode()
        self.scripts.append(script)
        self.returncode = self.returncode_wanted
        if self.returncode or not script.endswith("COMMIT;\n"):
            return
        for table, columns, data in re.findall(
                r"COPY public\.(\w+) \(([^)]*)\) FROM STDIN;\n(.*?)\\\.\n", script, re.S):
            names = columns.split(",")
            for line in data.splitlines():
                row = dict(zip(names, map(unescape, line.split("\t"))))
                if "n" in row:
                    row["n"], row["published"] = int(row["n"]), row["published"] == "t"
                self.engine.records.setdefault(table, {})[row["id"]] = row

    def wait(self, timeout=None):
        self.close()
        return self.returncode

    def kill(self):
        self.returncode = -9


class Case(TempCase):
    def setUp(self):
        super().setUp()
        for target in (patch.object(dataset, "load_profiles", return_value=SMALL),
                       patch.object(fixtures, "DATASETS", (POSTS,))):
            target.start()
            self.addCleanup(target.stop)
        self.manifest = fixtures.build_manifest(POSTS)
        self.engine = Engine()
        self.stack = Stack(self.engine)
        self.psql = Psql(self.engine)
        self.clients = []

        class Worker:
            def __init__(worker, port, seconds):
                self.clients.append(worker)
                worker.closed = False

            def request(worker, *args):
                return self.engine.request(*args)

            def close(worker):
                worker.closed = True

        for target in (patch.object(seeding.seed_ruxbase, "Client",
                                    lambda port, seconds: self.engine),
                       patch.object(seeding_native, "PersistentClient", Worker),
                       patch.object(seeding_db.subprocess, "Popen", self.psql)):
            target.start()
            self.addCleanup(target.stop)

    def provision(self, mode="native", workers=4, batch_size=25, progress=None):
        config = seeding.SeedConfig(mode, workers, batch_size)
        args = (self.stack, self.manifest, self.dir, config)
        return seeding.provision(*args, progress) if progress else seeding.provision(*args)


class Config(unittest.TestCase):
    def test_defaults_are_valid(self):
        config = seeding.SeedConfig()
        self.assertEqual((config.mode, config.workers, config.batch_size), ("fast", 4, 100))

    def test_out_of_range_values_are_refused(self):
        for bad in ({"mode": "bulk"}, {"workers": 3}, {"workers": True}, {"batch_size": 24},
                    {"batch_size": 501}, {"batch_size": 100.0}):
            with self.subTest(bad), self.assertRaises(fixtures.FixtureError):
                seeding.SeedConfig(**bad)


class Native(Case):
    def test_seeds_every_record_and_returns_credentials_and_stats(self):
        result = self.provision()
        self.assertEqual(len(self.engine.records["bench_posts"]), POSTS)
        self.assertEqual(len(self.engine.records["bench_comments"]), POSTS)
        self.assertEqual(len(result["users"]), 200)
        self.assertNotEqual(result["superuser"]["password"], self.stack.exposed)
        stats = result["stats"]
        self.assertEqual((stats["mode"], stats["workers"], stats["batch_size"]), ("native", 4, 25))
        self.assertEqual(stats["records"], self.manifest["total_rows"])
        self.assertGreater(stats["records_per_second"], 0)
        self.assertLessEqual({"posts", "comments", "verify", "total"}, set(stats["timings"]))
        self.assertTrue(all(worker.closed for worker in self.clients))

    def test_a_table_completes_before_the_next_starts(self):
        self.provision(workers=8)
        order = [table for table, _ in self.engine.batches]
        self.assertEqual(list(dict.fromkeys(order)), ["bench_" + t for t in dataset.TABLES])
        self.assertEqual(order, sorted(order, key=order.index))

    def test_never_holds_more_than_one_batch_per_worker(self):
        produced, real = [], dataset.rows

        def counting(table, posts, seed):
            for row in real(table, posts, seed):
                if table == "comments":
                    produced.append(1)
                yield row

        lead = []

        def watch(stage, done, total):
            if stage == "comments":
                lead.append(len(produced) - done)

        with patch.object(dataset, "rows", counting), \
                patch.object(seeding, "verify_contents"):
            self.provision(workers=2, progress=watch)
        self.assertLessEqual(max(lead), 2 * 25)

    def test_progress_reports_each_table_to_completion(self):
        seen = {}
        self.provision(progress=lambda stage, done, total: seen.update({stage: (done, total)}))
        self.assertEqual(seen["posts"], (POSTS, POSTS))
        self.assertEqual(seen["users"], (200, 200))

    def test_password_hashing_is_spread_over_small_batches(self):
        self.provision(batch_size=500)
        sizes = [size for table, size in self.engine.batches if table == "bench_users"]
        self.assertEqual(sizes, [seeding.USER_BATCH] * (200 // seeding.USER_BATCH))

    def test_batch_limit_is_raised_and_then_restored(self):
        self.provision(batch_size=100)
        self.assertEqual(self.engine.patches[-2]["maxRequests"], 100)
        self.assertEqual(self.engine.batch, fixtures.BATCH_SETTINGS)
        self.assertIn(("bench_posts", 100), self.engine.batches)

    def fault(self, *faults, table="bench_posts"):
        self.engine.faults, self.engine.fault_table = list(faults), table

    def test_a_lost_reply_is_reconciled_without_resending(self):
        self.fault("lost_reply")
        self.provision()
        self.assertEqual(sum(t == "bench_posts" for t, _ in self.engine.batches), POSTS // 25)
        self.assertEqual(len(self.engine.records["bench_posts"]), POSTS)

    def test_a_batch_that_never_arrived_is_resent_once(self):
        self.fault("dropped")
        self.provision()
        self.assertEqual(sum(t == "bench_posts" for t, _ in self.engine.batches), POSTS // 25 + 1)
        self.assertEqual(len(self.engine.records["bench_posts"]), POSTS)

    def test_repeated_loss_gives_up(self):
        self.fault(*["dropped"] * 10)
        with self.assertRaisesRegex(fixtures.FixtureError, "posts"):
            self.provision(workers=1)

    def test_failures_stop_the_seed(self):
        for fault in ("rejected", "wrong_id", "partial"):
            with self.subTest(fault):
                self.setUp()
                self.fault(fault)
                with self.assertRaisesRegex(fixtures.FixtureError, "posts"):
                    self.provision()
                self.assertNotIn("bench_comments", [t for t, _ in self.engine.batches])

    def test_tampered_content_fails_verification(self):
        real = seeding.verify_contents

        def tamper(client, stack, manifest, token):
            self.engine.records["bench_posts"]["p00000000000064"]["title"] = "tampered"
            real(client, stack, manifest, token)

        with patch.object(seeding, "verify_contents", tamper), \
                self.assertRaisesRegex(fixtures.FixtureError, "posts: persisted digest mismatch"):
            self.provision()

    def test_a_number_stored_as_text_fails_verification(self):
        real = seeding.verify_contents

        def tamper(client, stack, manifest, token):
            row = self.engine.records["bench_posts"]["p00000000000064"]
            row["n"] = str(row["n"])
            real(client, stack, manifest, token)

        with patch.object(seeding, "verify_contents", tamper), \
                self.assertRaisesRegex(fixtures.FixtureError, "mismatch"):
            self.provision()

    def test_errors_carry_no_password(self):
        self.fault("rejected", table="bench_users")
        with patch.object(seeding.secrets, "token_urlsafe", return_value="user-password-marker"), \
                self.assertRaises(fixtures.FixtureError) as caught:
            self.provision()
        for password in (self.stack.exposed, "user-password-marker"):
            self.assertNotIn(password, str(caught.exception))


class Fast(Case):
    def test_copies_posts_and_comments_in_one_transaction(self):
        result = self.provision("fast")
        self.assertEqual({t for t, _ in self.engine.batches},
                         {"bench_tenants", "bench_users", "bench_categories"})
        script, = self.psql.scripts
        self.assertTrue(script.startswith("BEGIN;\n"))
        self.assertTrue(script.endswith("COMMIT;\n"))
        self.assertEqual((script.count("COMMIT"), script.count("COPY public.")), (1, 2))
        self.assertNotRegex(script, "(?i)synchronous_commit|fsync|trigger|replication_role")
        self.assertEqual(self.psql.commands[0][:4], ["docker", "exec", "-i", "c" * 64])
        self.assertEqual(len(self.engine.records["bench_comments"]), POSTS)
        self.assertEqual(result["stats"]["mode"], "fast")
        self.assertIn("copy", result["stats"]["timings"])

    def test_an_unexpected_column_refuses_the_copy(self):
        self.stack.columns = {"bench_posts": [*next(dataset.rows("posts", POSTS, 42)), "created"]}
        with self.assertRaisesRegex(fixtures.FixtureError, "columns"):
            self.provision("fast")
        self.assertEqual(self.psql.scripts, [])

    def test_a_failed_copy_stops_the_seed(self):
        self.psql.returncode_wanted = 3
        with self.assertRaisesRegex(fixtures.FixtureError, "COPY failed"):
            self.provision("fast")

    def test_a_source_failure_never_commits(self):
        def rows():
            yield {"id": "a"}
            raise ValueError("broken source")

        with self.assertRaises(ValueError):
            seeding_db.copy_rows(self.stack, [("bench_posts", ["id"], rows())], timeout=60)
        self.assertNotIn("COMMIT", self.psql.scripts[0])

    def test_copy_text_escaping_round_trips(self):
        value = "a\tb\nc\\d\r\\."
        self.assertEqual(unescape(seeding_db.copy_text(value)), value)
        self.assertNotIn("\n", seeding_db.copy_text(value))
        self.assertEqual((seeding_db.copy_text(True), seeding_db.copy_text(7)), ("t", "7"))


class Persistent(unittest.TestCase):
    def test_one_connection_serves_many_requests_and_is_replaced_after_a_failure(self):
        made = []

        class Connection:
            sock = None

            def __init__(connection, host, port, timeout):
                made.append(connection)
                connection.fail, connection.closed = False, False

            def request(connection, *args, **kwargs):
                if connection.fail:
                    raise ConnectionResetError()

            def getresponse(connection):
                return type("R", (), {"status": 200, "read": lambda self, n: b'{"a":1}'})()

            def close(connection):
                connection.closed = True

        with patch.object(seeding_native.http.client, "HTTPConnection", Connection):
            client = seeding_native.PersistentClient(1234, 60)
            for _ in range(3):
                self.assertEqual(client.request("POST", "/api/batch", "t", {}), (200, {"a": 1}))
            self.assertEqual(len(made), 1)
            made[0].fail = True
            with self.assertRaises(ConnectionResetError):
                client.request("POST", "/api/batch", "t", {})
            client.request("POST", "/api/batch", "t", {})
        self.assertEqual((len(made), made[0].closed), (2, True))


if __name__ == "__main__":
    unittest.main()
