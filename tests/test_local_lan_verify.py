"""Live fixture and integrity verification: persisted content and ordinary-user authorization, read-only."""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import competitor_fixtures as cf
import dataset
import local_lan_campaign as camp
import local_lan_rehearsal as lr
import local_lan_trials as trials
import local_lan_verify as lv

LAN_HOST = "10.99.0.61"  # RFC1918 placeholder; the real LAN address never enters the repository
CONTROL = "/tmp/cm-placeholder"  # never used: subprocess is patched in the runner tests
MANIFEST = {}


def setUpModule():
    directory = os.path.join(tempfile.mkdtemp(), "dataset")
    MANIFEST.update(dataset.generate(directory, profile="small", seed=42))


def target(platform, *, remote=None, request=None, settings=None):
    return lv.Target(platform, LAN_HOST, lr.SUT_PORTS[platform], MANIFEST, settings or {}, remote, request)


def table_reports(modules):
    tables = {name: {"rows": MANIFEST["tables"][name]["rows"], "sha256": MANIFEST["tables"][name]["sha256"]}
              for name in dataset.TABLES}
    return json.dumps({"modules": modules, "tables": tables}, sort_keys=True)


def local_hashes(names):
    return {name: lv._local_sha256(f"{name}.py") for name in names}


RUXBASE_MODULES = ("dataset", "seed_ruxbase")
APPWRITE_MODULES = ("competitor_fixtures", "dataset", "seed_appwrite")
RUXBASE_SETTINGS = {"bench_dir": "/home/az/lbm/bench", "admin_env": "/srv/admin.env"}
APPWRITE_SETTINGS = {"bench_dir": "/home/az/lbm/bench", "key_file": "/srv/setup-key.local.json",
                     "project": "rbbench-lan3"}


class RemoteTimeoutTests(unittest.TestCase):
    def test_remote_runner_uses_the_timeout_it_is_given(self):
        seen = {}

        def fake_run(argv, **kwargs):
            seen["timeout"] = kwargs["timeout"]
            return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

        with mock.patch.object(lr.subprocess, "run", side_effect=fake_run):
            lr.remote_argv_runner(CONTROL, "ruxbase-sut", timeout=900)(["true"], None)
        self.assertEqual(seen["timeout"], 900)

    def test_remote_runner_default_timeout_is_unchanged_for_sampling(self):
        seen = {}

        def fake_run(argv, **kwargs):
            seen["timeout"] = kwargs["timeout"]
            return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

        with mock.patch.object(lr.subprocess, "run", side_effect=fake_run):
            lr.remote_argv_runner(CONTROL, "ruxbase-sut")(["true"], None)
        self.assertEqual(seen["timeout"], lr.COMMAND_TIMEOUT_SECONDS)


class CanonicalFixtureTests(unittest.TestCase):
    """The campaign binds only the canonical 200,700-record fixture; any other record count is refused."""

    def _manifest(self, posts):
        rows = {"tenants": 100, "users": 200, "categories": 400, "posts": posts, "comments": 100000}
        return {"profile": "medium", "seed": 42, "post_count": 100000,
                "tables": {name: {"rows": count, "sha256": "0" * 64} for name, count in rows.items()}}

    def _config(self):
        return {"lan_ip": LAN_HOST, "approved_ports": [lr.SUT_PORTS["ruxbase"]], "dataset": "/unused",
                "platforms": {"ruxbase": {}}}

    def test_a_fixture_short_of_the_canonical_record_count_is_refused(self):
        with mock.patch.object(lv.dataset, "verify", return_value=self._manifest(posts=99999)):
            with self.assertRaisesRegex(ValueError, "canonical set holds 200700"):
                lv.target_for("ruxbase", self._config(), None)

    def test_the_canonical_fixture_of_200700_records_is_accepted(self):
        with mock.patch.object(lv.dataset, "verify", return_value=self._manifest(posts=100000)):
            target = lv.target_for("ruxbase", self._config(), None)
        self.assertEqual(target.platform, "ruxbase")


class VerifierWiringTests(unittest.TestCase):
    def test_verifier_refuses_a_call_for_another_platform(self):
        verify = lv.verifier_for("ruxbase", {}, None)
        with self.assertRaises(ValueError):
            verify("supabase")

    def test_target_refuses_an_endpoint_port_that_is_not_approved(self):
        config = {"lan_ip": LAN_HOST, "approved_ports": [18080], "dataset": "/unused"}
        with mock.patch.object(lv.dataset, "verify", return_value=MANIFEST):
            with self.assertRaises(ValueError):
                lv.target_for("ruxbase", config, None)


class OrdinaryUserProbeTests(unittest.TestCase):
    CREDS = {"BENCH_USER_TOKEN": "tok-own", "BENCH_SUPABASE_ANON_KEY": "anon-key",
             "BENCH_APPWRITE_PROJECT": "rbbench-lan3"}

    def run_probe(self, platform, respond):
        own, foreign = lv._probe_records(target(platform))
        seen = []

        def request(origin, method, path, headers, body=None, **_):
            seen.append((method, path, dict(headers)))
            return respond(platform, path, headers, own, foreign)

        with mock.patch.object(lv, "_credentials", return_value=self.CREDS):
            lv._check_ordinary_user(target(platform, request=request), self.CREDS)
        return seen

    @staticmethod
    def native_body(platform, expected):
        """The platform's own response shape for the canonical row, as auth_probe.matching expects it."""
        if platform == "supabase":
            return [expected]
        if platform == "trailbase":
            return dict(expected, id=int(expected["id"][1:], 16) + 1, logical_id=expected["id"],
                        published=int(expected["published"]))
        return expected

    @classmethod
    def honest(cls, platform, path, headers, own, foreign):
        authorized = "Authorization" in headers or "X-Appwrite-JWT" in headers or "apikey" in headers
        if path == own["path"] and authorized and "tok-own" in str(headers):
            return 200, cls.native_body(platform, own["expected"]), 1
        if path == own["path"]:
            return 401, None, 1
        return 404, None, 1

    def test_probe_passes_when_own_record_reads_back_and_others_are_denied(self):
        seen = self.run_probe("ruxbase", self.honest)
        self.assertEqual([method for method, _, _ in seen], ["GET", "GET", "GET"])

    def test_probe_sends_only_get_requests(self):
        seen = self.run_probe("trailbase", self.honest)
        self.assertTrue(all(method == "GET" for method, _, _ in seen))

    def test_probe_fails_when_another_tenants_record_is_readable(self):
        def leaky(platform, path, headers, own, foreign):
            if path == foreign["path"]:
                return 200, {"id": "x"}, 1
            return self.honest(platform, path, headers, own, foreign)

        with self.assertRaisesRegex(ValueError, "another tenant"):
            self.run_probe("ruxbase", leaky)

    def test_probe_fails_when_an_anonymous_request_reads_the_record(self):
        def open_read(platform, path, headers, own, foreign):
            if path == own["path"]:
                return 200, own["expected"], 1
            return self.honest(platform, path, headers, own, foreign)

        with self.assertRaisesRegex(ValueError, "anonymous"):
            self.run_probe("ruxbase", open_read)

    def test_probe_fails_when_the_own_record_does_not_read_back_exactly(self):
        def altered(platform, path, headers, own, foreign):
            if path == own["path"] and "tok-own" in str(headers):
                return 200, dict(own["expected"], title="changed"), 1
            return self.honest(platform, path, headers, own, foreign)

        with self.assertRaisesRegex(ValueError, "read back exactly"):
            self.run_probe("ruxbase", altered)

    def test_supabase_empty_list_for_another_tenant_counts_as_denied(self):
        def rls_filtered(platform, path, headers, own, foreign):
            if path == foreign["path"]:
                return 200, [], 1
            return self.honest(platform, path, headers, own, foreign)

        self.run_probe("supabase", rls_filtered)

    def test_appwrite_requests_carry_the_project_and_the_user_jwt(self):
        # Appwrite's native row matching is covered by its own seed tests; this checks the request headers.
        with mock.patch("auth_probe.matching", return_value=True):
            seen = self.run_probe("appwrite", self.honest)
        own_headers = seen[0][2]
        self.assertEqual(own_headers["X-Appwrite-Project"], "rbbench-lan3")
        self.assertEqual(own_headers["X-Appwrite-JWT"], "tok-own")


class PersistedScanTests(unittest.TestCase):
    def test_trailbase_scan_sends_the_manifest_on_stdin_and_the_script_as_argv(self):
        calls = []
        modules = local_hashes(lv.SQLITE_SCAN_MODULES)

        def remote(argv, stdin=None):
            calls.append((argv, stdin))
            return table_reports(modules)

        config = {"bench_dir": "/srv/bench", "db_path": "/srv/main.db", "auth_map": "/srv/map.json"}
        lv._scan_trailbase(target("trailbase", remote=remote, settings=config))
        argv, stdin = calls[0]
        self.assertEqual(argv[:2], ["python3", "-c"])
        self.assertEqual(json.loads(stdin), json.loads(json.dumps(MANIFEST, sort_keys=True)))

    def test_scan_refuses_output_from_a_sut_copy_that_differs_from_this_checkout(self):
        modules = {name: "0" * 64 for name in lv.SQLITE_SCAN_MODULES}
        config = {"bench_dir": "/srv/bench", "db_path": "/srv/main.db", "auth_map": "/srv/map.json"}
        with self.assertRaisesRegex(ValueError, "differ from this checkout"):
            lv._scan_trailbase(target("trailbase", remote=lambda argv, stdin=None: table_reports(modules),
                                      settings=config))

    def test_scan_requires_every_canonical_table(self):
        modules = local_hashes(lv.SQLITE_SCAN_MODULES)
        short = json.dumps({"modules": modules, "tables": {"users": {}}}, sort_keys=True)
        config = {"bench_dir": "/srv/bench", "db_path": "/srv/main.db", "auth_map": "/srv/map.json"}
        with self.assertRaisesRegex(ValueError, "every table"):
            lv._scan_trailbase(target("trailbase", remote=lambda argv, stdin=None: short, settings=config))

    def test_ruxbase_scan_runs_on_the_sut_and_never_calls_the_api_from_the_mac(self):
        seen = {}

        def remote(argv, stdin=None):
            seen["argv"], seen["stdin"] = argv, stdin
            return table_reports(local_hashes(RUXBASE_MODULES))

        with mock.patch.object(lv.sr, "Client", side_effect=AssertionError("API called from the Mac")):
            lv._scan_ruxbase(target("ruxbase", remote=remote, settings=RUXBASE_SETTINGS))
        self.assertEqual(seen["argv"][:2], ["python3", "-c"])
        self.assertIn(RUXBASE_SETTINGS["admin_env"], seen["argv"])
        self.assertEqual(json.loads(seen["stdin"]), MANIFEST)

    def test_ruxbase_scan_refuses_a_table_digest_that_differs_from_the_manifest(self):
        tables = {name: dict(MANIFEST["tables"][name]) for name in dataset.TABLES}
        tables["posts"]["sha256"] = "0" * 64
        remote = lambda argv, stdin=None: json.dumps({"modules": local_hashes(RUXBASE_MODULES), "tables": tables})
        with self.assertRaisesRegex(ValueError, "posts"):
            lv._scan_ruxbase(target("ruxbase", remote=remote, settings=RUXBASE_SETTINGS))

    def test_ruxbase_scan_propagates_a_failure_reported_by_the_sut(self):
        def remote(argv, stdin=None):
            raise OSError("command failed: CalledProcessError")

        with self.assertRaises(OSError):
            lv._scan_ruxbase(target("ruxbase", remote=remote, settings=RUXBASE_SETTINGS))

    def test_appwrite_scan_runs_on_the_sut_and_never_reads_the_setup_key_on_the_mac(self):
        seen = {}

        def remote(argv, stdin=None):
            seen["argv"] = argv
            return table_reports(local_hashes(APPWRITE_MODULES))

        with mock.patch.object(lv.sa, "Client", side_effect=AssertionError("API called from the Mac")):
            lv._scan_appwrite(target("appwrite", remote=remote, settings=APPWRITE_SETTINGS))
        self.assertIn(APPWRITE_SETTINGS["key_file"], seen["argv"])
        self.assertFalse(any("setup-key-value" in part for part in seen["argv"]))


class SutScriptsKeepCredentialsInsideTests(unittest.TestCase):
    """Runs the SUT-side scripts locally against stub modules and a local login server. The credential must
    reach the stub inside the process and must never appear in the script's output or errors."""
    TOKEN = "superuser-token-never-leaves-the-sut"
    KEY = "setup-key-never-leaves-the-sut"
    DIGEST = {"rows": 1, "sha256": "stub"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bench = self.tmp.name
        tables = repr(tuple(dataset.TABLES))
        self.write("dataset.py", f"TABLES = {tables}\n")
        self.write("seed_ruxbase.py", RUXBASE_STUB.replace("@TOKEN@", self.TOKEN))
        self.write("competitor_fixtures.py", "def canonical_users(manifest):\n    return [{'id': 'u1'}]\n")
        self.write("seed_appwrite.py", APPWRITE_STUB.replace("@KEY@", self.KEY))
        self.env = self.write("admin.env", "BENCH_ADMIN_EMAIL=admin@example.test\nBENCH_ADMIN_PASSWORD=pw-value\n")
        self.key_file = self.write("setup-key.local.json", json.dumps({"key": self.KEY}))
        self.port = self.start_login_server()

    def write(self, name, text):
        path = os.path.join(self.bench, name)
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(text)
        return path

    def start_login_server(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LoginHandler)
        server.token = self.TOKEN
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def run_ruxbase(self, manifest):
        argv = [sys.executable, "-c", lv.RUXBASE_SCAN_SCRIPT, self.bench, self.env, str(self.port),
                "127.0.0.1", "900"]
        return subprocess.run(argv, input=json.dumps(manifest), capture_output=True, text=True, timeout=60)

    def test_ruxbase_script_uses_the_superuser_token_and_prints_only_digests(self):
        done = self.run_ruxbase({"fail": False})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(self.TOKEN, done.stdout + done.stderr)
        report = json.loads(done.stdout)
        self.assertEqual(set(report["tables"]), set(dataset.TABLES))
        self.assertEqual(report["tables"][dataset.TABLES[0]], self.DIGEST)

    def test_ruxbase_script_reports_only_the_failure_class_and_keeps_the_token_out(self):
        done = self.run_ruxbase({"fail": True})
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("persisted scan failed: ValueError", done.stderr)
        self.assertNotIn(self.TOKEN, done.stdout + done.stderr)

    def test_appwrite_script_uses_the_setup_key_and_prints_only_digests(self):
        argv = [sys.executable, "-c", lv.APPWRITE_SCAN_SCRIPT, self.bench, self.key_file, str(self.port),
                "127.0.0.1", "rbbench-lan3", "900"]
        done = subprocess.run(argv, input=json.dumps(MANIFEST), capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(self.KEY, done.stdout + done.stderr)
        self.assertEqual(set(json.loads(done.stdout)["tables"]), set(dataset.TABLES))


RUXBASE_STUB = """\
TOKEN = "@TOKEN@"


class Client:
    def __init__(self, port, seconds, host="127.0.0.1"):
        self.port, self.host = port, host


def verify_table(client, table, manifest, token, *, evidence=None):
    if token != TOKEN:
        raise ValueError("superuser token was not passed through")
    if manifest.get("fail"):
        raise ValueError("posts: persisted digest mismatch")
    evidence[table] = {"rows": 1, "sha256": "stub"}
    return 1
"""

APPWRITE_STUB = """\
KEY = "@KEY@"


class Client:
    def __init__(self, port, project, seconds, host="127.0.0.1"):
        self.host = host


def scan_table(client, table, manifest, mapping, key):
    if key != KEY:
        raise ValueError("setup key was not passed through")
    return {"rows": 1, "sha256": "stub"}
"""


class LoginHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.dumps({"token": self.server.token}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class CampaignWiringTests(unittest.TestCase):
    @staticmethod
    def config():
        lifecycle = {platform: {"kind": "compose", "port": lr.SUT_PORTS[platform]} for platform in camp.PLATFORM_ORDER}
        return {"lifecycle": lifecycle, "lan_ip": LAN_HOST, "approved_ports": list(lr.SUT_PORTS.values())}

    def test_every_platform_has_a_live_verifier_wired_into_the_lifecycle_specs(self):
        self.assertEqual(set(trials.FIXTURE_VERIFIERS), set(camp.PLATFORM_ORDER))
        specs = trials.lifecycle_specs(self.config(), lambda argv, stdin=None: "")
        for platform in camp.PLATFORM_ORDER:
            with self.subTest(platform=platform):
                self.assertTrue(callable(specs[platform]["verify"]))

    def test_building_the_specs_runs_no_sut_command(self):
        def refuse(argv, stdin=None):
            raise AssertionError("no SUT command may run while specs are built")

        specs = trials.lifecycle_specs(self.config(), refuse)
        self.assertEqual(len(specs), len(camp.PLATFORM_ORDER))

    def test_trial_credentials_are_fetched_from_the_lan_host(self):
        args = trials._platform_args("ruxbase", {"users_file": "/u.json"}, LAN_HOST)
        self.assertEqual(args.host, LAN_HOST)


class OrdinaryUserHeaderTests(unittest.TestCase):
    def test_trailbase_sends_the_bearer_scheme_the_server_requires(self):
        headers = lv._headers("trailbase", {"BENCH_USER_TOKEN": "tok"}, authorized=True)
        self.assertEqual(headers["Authorization"], "Bearer tok")

    def test_ruxbase_keeps_the_raw_token_it_accepts(self):
        headers = lv._headers("ruxbase", {"BENCH_USER_TOKEN": "tok"}, authorized=True)
        self.assertEqual(headers["Authorization"], "tok")

    def test_anonymous_request_carries_no_authorization(self):
        headers = lv._headers("trailbase", {"BENCH_USER_TOKEN": "tok"}, authorized=False)
        self.assertNotIn("Authorization", headers)


if __name__ == "__main__":
    unittest.main()
