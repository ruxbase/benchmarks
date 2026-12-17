"""TDD for the TUNNEL_REHEARSAL path: an SSH forward to SUT loopback, never LAN evidence.

The rehearsal exercises the real runner, k6 and samplers. Its receipts are labelled
origin_kind=TUNNEL_REHEARSAL and are not LAN measurements.
"""

import pathlib
import unittest

import local_lan_rehearsal as rh

TUNNEL = 28090
ORIGIN = f"http://127.0.0.1:{TUNNEL}"
USER_ID = "u0000000000000001"
USER_EMAIL = "bench000@example.invalid"


class RehearsalOriginTests(unittest.TestCase):
    def test_admits_only_the_canonical_loopback_tunnel_origin(self):
        self.assertEqual(rh.admit_rehearsal_origin(ORIGIN, TUNNEL)["origin"], ORIGIN)

    def test_refuses_every_non_canonical_form(self):
        bad_origins = (
            "http://10.99.0.61:28090",
            "http://localhost:28090",
            "https://127.0.0.1:28090",
            "http://127.0.0.1:18090",
            "http://user:secret@127.0.0.1:28090",
            "http://127.0.0.1:28090/",
            "http://127.0.0.1:28090?x=1",
        )
        for origin in bad_origins:
            with self.subTest(origin=origin):
                with self.assertRaises(ValueError):
                    rh.admit_rehearsal_origin(origin, TUNNEL)

    def test_refuses_privileged_or_out_of_range_tunnel_ports(self):
        for port in (0, 80, 70000):
            with self.subTest(port=port):
                with self.assertRaises(ValueError):
                    rh.admit_rehearsal_origin(f"http://127.0.0.1:{port}", port)


class RehearsalWorkloadTests(unittest.TestCase):
    def test_workload_is_labelled_as_tunnel_rehearsal_not_lan(self):
        workload = rh.build_rehearsal_workload("ruxbase", ORIGIN, MANIFEST, "read", 100, 10, tunnel_port=TUNNEL)
        self.assertEqual(workload["origin"], ORIGIN)
        self.assertEqual(workload["origin_kind"], rh.REHEARSAL_KIND)
        self.assertEqual(workload["mode"], "read")

    def test_lan_origin_is_not_accepted_by_the_rehearsal_builder(self):
        with self.assertRaises(ValueError):
            rh.build_rehearsal_workload("ruxbase", "http://10.99.0.61:18090", MANIFEST, "read", 100, 10,
                                        tunnel_port=TUNNEL)


class UserTokenTests(unittest.TestCase):
    def test_token_is_returned_from_stdout_and_never_placed_in_arguments(self):
        seen = {}

        def run(argv, stdin):
            seen["argv"], seen["stdin"] = argv, stdin
            return "tok.value.123\n"

        token = rh.fetch_user_token(run, users_file="/path/users.local.json", user_email=USER_EMAIL, port=18090)
        self.assertEqual(token, "tok.value.123")
        self.assertNotIn("tok.value.123", " ".join(seen["argv"]))
        self.assertIn("auth-with-password", seen["stdin"])

    def test_empty_or_multiline_output_is_refused(self):
        for output in ("", "a\nb\n"):
            with self.subTest(output=output):
                with self.assertRaises(ValueError):
                    rh.fetch_user_token(lambda argv, stdin: output, users_file="/p", user_email=USER_EMAIL, port=18090)


MANIFEST = {"profile": "small", "post_count": 200, "seed": 42}


class CommandTests(unittest.TestCase):
    def test_ssh_command_reuses_the_existing_master_without_a_new_login(self):
        argv = rh.ssh_command("/tmp/cm-x", "lab-sut", "echo ok")
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("ControlPath=/tmp/cm-x", argv)
        self.assertEqual(argv[-2:], ["lab-sut", "echo ok"])

    def test_remote_argv_runner_quotes_each_argument_and_passes_stdin(self):
        from unittest import mock

        seen = {}

        def fake_checked(argv, stdin=None, timeout=None):
            seen["argv"], seen["stdin"] = argv, stdin
            return ""

        with mock.patch("local_lan_rehearsal._checked", side_effect=fake_checked):
            rh.remote_argv_runner("/tmp/cm-x", "lab-sut")(["python3", "-", "/p with space/users.json"], "SCRIPT")
        self.assertEqual(seen["argv"][-1], "python3 - '/p with space/users.json'")
        self.assertEqual(seen["stdin"], "SCRIPT")

    def test_forward_spec_binds_loopback_on_both_ends(self):
        self.assertEqual(rh.forward_spec(TUNNEL), "127.0.0.1:28090:127.0.0.1:18090")

    def test_subprocess_failures_become_os_errors_for_the_sampler(self):
        import subprocess
        from unittest import mock

        failure = subprocess.CalledProcessError(255, ["ssh"])
        with mock.patch("local_lan_rehearsal.subprocess.run", side_effect=failure):
            with self.assertRaises(OSError):
                rh.run_local(["top"])

    def test_cli_bounds_refuse_unsupported_modes_and_rates(self):
        base = ["--dataset", "/d", "--out-root", "/o", "--users-file", "/u", "--project", "rbbench-375d5470ea20",
                "--ssh-target", "lab-sut", "--control-path", "/tmp/cm"]
        with self.assertRaises(SystemExit):
            rh.parse_args(["--mode", "timed_crud", "--rate", "100", *base])
        with self.assertRaises(SystemExit):
            rh.parse_args(["--mode", "read", "--rate", "0", *base])
        self.assertEqual(rh.parse_args(["--mode", "read", "--rate", "100", *base]).seconds, 10)


class SupabaseRehearsalTests(unittest.TestCase):
    def test_supabase_forward_targets_the_gateway_port_on_loopback(self):
        self.assertEqual(rh.forward_spec(TUNNEL, 18080), "127.0.0.1:28090:127.0.0.1:18080")

    def test_supabase_workload_is_labelled_as_tunnel_rehearsal(self):
        workload = rh.build_rehearsal_workload("supabase", ORIGIN, MANIFEST, "read", 100, 10, tunnel_port=TUNNEL)
        self.assertEqual(workload["platform"], "supabase")
        self.assertEqual(workload["origin_kind"], rh.REHEARSAL_KIND)

    def test_supabase_credentials_are_returned_as_env_values_never_as_arguments(self):
        seen = []

        def run(argv, stdin=None):
            seen.append(" ".join(argv))
            if argv[0] == "sed":
                return "anon.key.value\n"
            return "user.access.token\n"

        env = rh.fetch_supabase_env(run, users_file="/u.json", user_email=USER_EMAIL, env_file="/e", port=18080)
        self.assertEqual(env, {"BENCH_USER_TOKEN": "user.access.token",
                               "BENCH_SUPABASE_ANON_KEY": "anon.key.value"})
        self.assertFalse(any("user.access.token" in arg or "anon.key.value" in arg for arg in seen))


class SupabaseTokenScriptTests(unittest.TestCase):
    """Runs the real remote token script against a loopback stub of the GoTrue token endpoint."""

    def test_token_script_strips_env_newlines_and_returns_only_the_access_token(self):
        import json
        import subprocess
        import sys
        import tempfile
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        seen = {}

        class Stub(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["apikey"] = self.headers.get("apikey")
                seen["path"] = self.path
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = json.dumps({"access_token": "stub.access.token"}).encode()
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
            with tempfile.TemporaryDirectory() as root:
                users = pathlib.Path(root, "users.json")
                users.write_text(json.dumps({"u1": {"email": USER_EMAIL, "password": "pw"}}))
                env = pathlib.Path(root, ".env")
                env.write_text("ANON_KEY=anon.key.value\n")
                result = subprocess.run(
                    [sys.executable, "-", str(users), USER_EMAIL, str(server.server_port), str(env)],
                    input=rh.SUPABASE_TOKEN_SCRIPT, capture_output=True, text=True, timeout=30)
        finally:
            server.shutdown()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "stub.access.token")
        self.assertEqual(seen["apikey"], "anon.key.value")
        self.assertEqual(seen["path"], "/auth/v1/token?grant_type=password")


class TrailBaseRehearsalTests(unittest.TestCase):
    def test_trailbase_forward_targets_the_native_port_on_loopback(self):
        self.assertEqual(rh.forward_spec(TUNNEL, rh.SUT_PORTS["trailbase"]), "127.0.0.1:28090:127.0.0.1:4000")

    def test_trailbase_credential_is_one_token_from_the_login_route(self):
        seen = []

        def run(argv, stdin=None):
            seen.append(stdin)
            return "tb.token.value\n"

        env = rh.fetch_trailbase_env(run, users_file="/u.json", user_email=USER_EMAIL, port=4000)
        self.assertEqual(env, {"BENCH_USER_TOKEN": "tb.token.value"})
        self.assertIn("/api/auth/v1/login", seen[0])

    def test_trailbase_samplers_accept_a_native_process_id(self):
        samplers = rh.rehearsal_samplers(lambda command: "", lambda command: "", native_pid=4242)
        self.assertEqual(set(samplers), {"mac", "sut"})


class TrailBaseTokenScriptTests(unittest.TestCase):
    def test_token_script_returns_only_the_auth_token_from_the_login_response(self):
        import json
        import subprocess
        import sys
        import tempfile
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        seen = {}

        class Stub(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["path"] = self.path
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = json.dumps({"auth_token": "stub.tb.token"}).encode()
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
            with tempfile.TemporaryDirectory() as root:
                users = pathlib.Path(root, "users.json")
                users.write_text(json.dumps({"u1": {"email": USER_EMAIL, "password": "pw"}}))
                result = subprocess.run(
                    [sys.executable, "-", str(users), USER_EMAIL, str(server.server_port)],
                    input=rh.TRAILBASE_TOKEN_SCRIPT, capture_output=True, text=True, timeout=30)
        finally:
            server.shutdown()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "stub.tb.token")
        self.assertEqual(seen["path"], "/api/auth/v1/login")


APPWRITE_PROJECT = "rbbench-appwrite-lan"


class AppwriteRehearsalTests(unittest.TestCase):
    def test_appwrite_rehearsal_targets_the_gateway_on_loopback(self):
        self.assertEqual(rh.SUT_PORTS["appwrite"], 18080)
        self.assertEqual(rh.forward_spec(TUNNEL, rh.SUT_PORTS["appwrite"]), "127.0.0.1:28090:127.0.0.1:18080")

    def test_appwrite_credentials_are_a_jwt_and_the_benchmark_project(self):
        seen = []

        def run(argv, stdin=None):
            seen.append(argv)
            return "aaa.bbb.ccc\n"

        env = rh.fetch_appwrite_env(run, users_file="/u.json", user_email=USER_EMAIL, port=18080,
                                    project=APPWRITE_PROJECT)
        self.assertEqual(env, {"BENCH_USER_TOKEN": "aaa.bbb.ccc", "BENCH_APPWRITE_PROJECT": APPWRITE_PROJECT})
        self.assertEqual(seen[0][-2], APPWRITE_PROJECT)

    def test_appwrite_project_must_be_a_benchmark_project_name(self):
        def run(argv, stdin=None):
            return "aaa.bbb.ccc"

        with self.assertRaises(ValueError):
            rh.fetch_appwrite_env(run, users_file="/u.json", user_email=USER_EMAIL, port=18080,
                                  project="bad;rm -rf /")


class AppwriteTokenScriptTests(unittest.TestCase):
    """Runs the real remote script against a loopback stub of the two Appwrite account routes."""

    def serve(self, seen):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Stub(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                seen.setdefault("paths", []).append(self.path)
                seen["project"] = self.headers.get("X-Appwrite-Project")
                if self.path == "/v1/account/sessions/email":
                    if json.loads(body).get("password") != "good-pw":
                        return self.reply(401, {"message": "invalid credentials"})
                    return self.reply(201, {"userId": "u1"},
                                      cookie=f"a_session_{APPWRITE_PROJECT}=c2Vzc2lvbg%3D%3D; Path=/")
                if self.path == "/v1/account/jwts":
                    seen["cookie"] = self.headers.get("Cookie")
                    return self.reply(201, {"jwt": "stub.jwt.value"})
                return self.reply(404, {})

            def reply(self, status, payload, cookie=None):
                raw = json.dumps(payload).encode()
                self.send_response(status)
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def run_script(self, password):
        import json
        import subprocess
        import sys
        import tempfile

        seen = {}
        server = self.serve(seen)
        try:
            with tempfile.TemporaryDirectory() as root:
                users = pathlib.Path(root, "users.json")
                users.write_text(json.dumps({"u1": {"email": USER_EMAIL, "password": password}}))
                result = subprocess.run(
                    [sys.executable, "-", str(users), USER_EMAIL, str(server.server_port), APPWRITE_PROJECT],
                    input=rh.APPWRITE_TOKEN_SCRIPT, capture_output=True, text=True, timeout=30)
        finally:
            server.shutdown()
            server.server_close()
        return result, seen

    def test_token_script_returns_only_the_jwt_after_session_login(self):
        result, seen = self.run_script("good-pw")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "stub.jwt.value")
        self.assertEqual(seen["paths"], ["/v1/account/sessions/email", "/v1/account/jwts"])
        self.assertEqual(seen["project"], APPWRITE_PROJECT)
        self.assertIn(f"a_session_{APPWRITE_PROJECT}=", seen["cookie"])

    def test_rejected_login_fails_without_printing_a_credential(self):
        result, _ = self.run_script("wrong-pw")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("wrong-pw", result.stderr)


if __name__ == "__main__":
    unittest.main()
