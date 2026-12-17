"""Live fixture and integrity verification: persisted content and ordinary-user authorization, read-only."""
import json
import os
import subprocess
import tempfile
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

    def test_ruxbase_scan_checks_every_table_with_the_admin_token_on_the_lan_host(self):
        clients, tokens = [], []

        def verify_table(client, table, manifest, token, **_):
            clients.append(client.host)
            tokens.append(token)

        with mock.patch.object(lv.sr, "verify_table", side_effect=verify_table):
            lv._scan_ruxbase(target("ruxbase", remote=lambda argv, stdin=None: "admin-token",
                                    settings={"admin_env": "/srv/admin.env"}))
        self.assertEqual(len(clients), len(dataset.TABLES))
        self.assertEqual(set(clients), {LAN_HOST})
        self.assertEqual(set(tokens), {"admin-token"})

    def test_ruxbase_scan_requests_the_per_table_digest_for_every_table(self):
        evidence_seen = []

        def verify_table(client, table, manifest, token, *, evidence=None):
            evidence_seen.append(evidence)

        with mock.patch.object(lv.sr, "verify_table", side_effect=verify_table):
            lv._scan_ruxbase(target("ruxbase", remote=lambda argv, stdin=None: "admin-token",
                                    settings={"admin_env": "/srv/admin.env"}))
        self.assertEqual(len(evidence_seen), len(dataset.TABLES))
        self.assertTrue(all(isinstance(item, dict) for item in evidence_seen))

    def test_ruxbase_scan_propagates_a_mismatch_instead_of_passing(self):
        with mock.patch.object(lv.sr, "verify_table", side_effect=ValueError("posts: persisted count mismatch")):
            with self.assertRaisesRegex(ValueError, "count mismatch"):
                lv._scan_ruxbase(target("ruxbase", remote=lambda argv, stdin=None: "admin-token",
                                        settings={"admin_env": "/srv/admin.env"}))

    def test_appwrite_scan_uses_the_setup_key_on_the_lan_host_with_identity_mapping(self):
        hosts, keys, mappings = [], [], []

        def scan_table(client, table, manifest, mapping, key):
            hosts.append(client.host)
            keys.append(key)
            mappings.append(mapping)

        remote = lambda argv, stdin=None: json.dumps({"key": "setup-key-value"})
        with mock.patch.object(lv.sa, "scan_table", side_effect=scan_table):
            lv._scan_appwrite(target("appwrite", remote=remote,
                                     settings={"key_file": "/srv/setup-key.local.json", "project": "rbbench-lan3"}))
        self.assertEqual(set(hosts), {LAN_HOST})
        self.assertEqual(set(keys), {"setup-key-value"})
        expected = {user["id"]: user["id"] for user in cf.canonical_users(MANIFEST)}
        self.assertTrue(all(mapping == expected for mapping in mappings))
        self.assertEqual(len(mappings), len(dataset.TABLES))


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


if __name__ == "__main__":
    unittest.main()
