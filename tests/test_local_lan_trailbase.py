import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import local_lan_trailbase as tb  # noqa: E402

EMAIL_1 = "bench001@example.invalid"
EMAIL_2 = "bench002@example.invalid"
ADMIN_EMAIL = "admin@example.invalid"


def table_names(db_path):
    connection = sqlite3.connect(db_path)
    try:
        return [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    finally:
        connection.close()


def make_auth_db(root, rows):
    db = os.path.join(root, "main.db")
    connection = sqlite3.connect(db)
    connection.execute("CREATE TABLE _user (id BLOB NOT NULL, email TEXT NOT NULL, username TEXT)")
    connection.executemany("INSERT INTO _user VALUES (?, ?, ?)", rows)
    connection.commit()
    connection.close()
    return db


class ChangePasswordArgvTests(unittest.TestCase):
    def test_password_change_uses_the_official_cli_with_an_explicit_depot(self):
        argv = tb.change_password_argv("/app/trail", "/depot", "admin", "pw")
        self.assertEqual(argv, ["/app/trail", "--depot", "/depot", "user", "change-password", "admin", "pw"])


class CredentialTests(unittest.TestCase):
    def test_each_canonical_user_gets_its_own_password(self):
        users = [{"id": "u1", "email": EMAIL_1}, {"id": "u2", "email": EMAIL_2}]
        passwords = iter(["pw-a", "pw-b"])
        credentials = tb.make_credentials(users, new_password=lambda: next(passwords))
        self.assertEqual(credentials, {"u1": {"email": EMAIL_1, "password": "pw-a"},
                                       "u2": {"email": EMAIL_2, "password": "pw-b"}})

    def test_default_passwords_are_unique_and_long(self):
        users = [{"id": f"u{i}", "email": f"bench{i:03d}@example.invalid"} for i in range(50)]
        passwords = [entry["password"] for entry in tb.make_credentials(users).values()]
        self.assertEqual(len(set(passwords)), 50)
        self.assertTrue(all(len(password) >= 30 for password in passwords))


class AdminAccountBodyTests(unittest.TestCase):
    def test_accounts_are_verified_and_never_admin(self):
        self.assertEqual(tb.admin_user_body(EMAIL_1, "pw"),
                         {"email": EMAIL_1, "password": "pw", "verified": True, "admin": False})


class CreateAccountsTests(unittest.TestCase):
    CREDENTIALS = {"u1": {"email": EMAIL_1, "password": "pw-one"}, "u2": {"email": EMAIL_2, "password": "pw-two"}}

    def test_one_admin_create_per_canonical_user_in_order(self):
        calls = []

        def post(path, body):
            calls.append((path, body))
            return 200, {"id": "x"}

        tb.create_accounts(self.CREDENTIALS, post)
        self.assertEqual([path for path, _ in calls], ["/api/_admin/user", "/api/_admin/user"])
        self.assertEqual([body["email"] for _, body in calls], [EMAIL_1, EMAIL_2])
        self.assertTrue(all(body["verified"] and not body["admin"] for _, body in calls))

    def test_failed_create_is_refused_without_echoing_the_password(self):
        with self.assertRaises(OSError) as raised:
            tb.create_accounts(self.CREDENTIALS, lambda path, body: (400, {"error": "policy"}))
        self.assertNotIn("pw-one", str(raised.exception))
        self.assertIn("400", str(raised.exception))


class AdminLoginTests(unittest.TestCase):
    def test_returns_the_auth_token_from_the_login_response(self):
        seen = []

        def post(path, body):
            seen.append((path, body))
            return 200, {"auth_token": "admin.token", "csrf_token": "csrf.value"}

        self.assertEqual(tb.admin_login(post, ADMIN_EMAIL, "pw"), ("admin.token", "csrf.value"))
        self.assertEqual(seen, [("/api/auth/v1/login", {"email": ADMIN_EMAIL, "password": "pw"})])

    def test_rejected_login_is_refused(self):
        with self.assertRaises(OSError):
            tb.admin_login(lambda path, body: (401, {}), ADMIN_EMAIL, "pw")

    def test_login_without_a_csrf_token_is_refused(self):
        with self.assertRaises(OSError):
            tb.admin_login(lambda path, body: (200, {"auth_token": "t"}), ADMIN_EMAIL, "pw")


class HttpPostTests(unittest.TestCase):
    def test_sends_bearer_and_csrf_headers_and_parses_json(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        seen = {}

        class Stub(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["auth"] = self.headers.get("Authorization")
                seen["csrf"] = self.headers.get("CSRF-Token")
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = b'{"id": "x"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            status, payload = tb.http_post(server.server_port, "/api/_admin/user", {"a": 1},
                                           token="tok", csrf="csrf")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual((status, payload), (200, {"id": "x"}))
        self.assertEqual(seen, {"auth": "Bearer tok", "csrf": "csrf"})


class IdentityMapTests(unittest.TestCase):
    CREDENTIALS = {"u1": {"email": EMAIL_1, "password": "p"}, "u2": {"email": EMAIL_2, "password": "p"}}

    def test_maps_each_canonical_user_to_the_native_id_as_lowercase_hex(self):
        rows = [(bytes(range(16)), EMAIL_1), (bytes([255] * 16), EMAIL_2)]
        mapping = tb.native_identity_map(rows, self.CREDENTIALS)
        self.assertEqual(mapping, {"u1": "000102030405060708090a0b0c0d0e0f", "u2": "ff" * 16})

    def test_extra_auth_accounts_are_ignored(self):
        rows = [(bytes(range(16)), EMAIL_1), (bytes([255] * 16), EMAIL_2),
                (bytes([1] * 16), "admin@example.invalid")]
        self.assertEqual(len(tb.native_identity_map(rows, self.CREDENTIALS)), 2)

    def test_missing_auth_account_is_refused(self):
        with self.assertRaises(ValueError):
            tb.native_identity_map([(bytes(range(16)), EMAIL_1)], self.CREDENTIALS)

    def test_duplicate_auth_email_is_refused(self):
        rows = [(bytes(range(16)), EMAIL_1), (bytes([1] * 16), EMAIL_1)]
        with self.assertRaises(ValueError):
            tb.native_identity_map(rows, self.CREDENTIALS)

    def test_non_sixteen_byte_identity_is_refused(self):
        rows = [(bytes(range(15)), EMAIL_1), (bytes([255] * 16), EMAIL_2)]
        with self.assertRaises(ValueError):
            tb.native_identity_map(rows, self.CREDENTIALS)


class AuthRowsTests(unittest.TestCase):
    def test_reads_id_and_email_from_the_auth_table(self):
        with tempfile.TemporaryDirectory() as root:
            db = make_auth_db(root, [(bytes(range(16)), EMAIL_1, None)])
            self.assertEqual(tb.read_auth_rows(db), [(bytes(range(16)), EMAIL_1)])

    def test_admin_email_is_read_by_the_builtin_username(self):
        with tempfile.TemporaryDirectory() as root:
            db = make_auth_db(root, [(bytes([9] * 16), ADMIN_EMAIL, "admin"),
                                     (bytes(range(16)), EMAIL_1, None)])
            self.assertEqual(tb.read_admin_email(db), ADMIN_EMAIL)


class ExecuteSeedTests(unittest.TestCase):
    def test_failed_statement_rolls_back_the_whole_import(self):
        with tempfile.TemporaryDirectory() as root:
            db = os.path.join(root, "main.db")
            sql = ("PRAGMA foreign_keys=ON; BEGIN IMMEDIATE; CREATE TABLE t (x INTEGER);"
                   "INSERT INTO t VALUES (1);"
                   "CREATE TEMP TABLE bench_assert (ok INTEGER CHECK(ok=1));"
                   "INSERT INTO bench_assert SELECT 0; COMMIT;")
            with self.assertRaises(ValueError):
                tb.execute_seed(db, sql)
            self.assertEqual(table_names(db), [])

    def test_successful_import_commits_every_statement(self):
        with tempfile.TemporaryDirectory() as root:
            db = os.path.join(root, "main.db")
            tb.execute_seed(db, "BEGIN IMMEDIATE; CREATE TABLE t (x INTEGER); INSERT INTO t VALUES (1); COMMIT;")
            self.assertEqual(table_names(db), ["t"])


class RecordApiConfigTests(unittest.TestCase):
    RECORD_APIS = ("# merge note, not part of the config\n"
                   'record_apis {\n name: "bench_posts"\n table_name: "bench_posts"\n}\n')

    def test_appends_record_api_blocks_without_the_comment_header(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "config.textproto")
            with open(path, "w", encoding="utf-8") as fp:
                fp.write("server {\n}\n")
            tb.append_record_apis(path, self.RECORD_APIS)
            with open(path, encoding="utf-8") as fp:
                text = fp.read()
            self.assertIn('record_apis {\n name: "bench_posts"', text)
            self.assertNotIn("# merge note", text)

    def test_second_append_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "config.textproto")
            with open(path, "w", encoding="utf-8") as fp:
                fp.write("server {\n}\n")
            tb.append_record_apis(path, self.RECORD_APIS)
            with self.assertRaises(ValueError):
                tb.append_record_apis(path, self.RECORD_APIS)


class PrivateJsonTests(unittest.TestCase):
    def test_write_is_exclusive_and_owner_only(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "users.local.json")
            tb.write_private_json(path, {"a": 1})
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
            with self.assertRaises(FileExistsError):
                tb.write_private_json(path, {"a": 2})
            self.assertEqual(tb.read_private_json(path), {"a": 1})


if __name__ == "__main__":
    unittest.main()
