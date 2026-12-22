"""Fixture manifests and API provisioning with a protocol double. No Docker."""
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import dataset
import seed_ruxbase
from singlehost import fixtures
from singlehost.proc import CommandError, CommandTimeout
from tests.test_seed_ruxbase import FakeClient

SUPERUSER = {"email": "admin@bench.invalid", "password": "synthetic"}


class SettingsClient(FakeClient):
    """Batch requests stay disabled until the settings are changed, as on a fresh engine.
    The superuser is the installer's one plus the disposable one, whose password can change."""
    batch = {"enabled": False, "maxRequests": 50, "timeout": 3}
    password, ignores_change = None, False

    def request(self, method, path, token=None, body=None):
        if path.startswith("/api/collections/_superusers/"):
            return self.superuser(method, path, body)
        if path == "/api/settings":
            if method == "PATCH":
                self.batch = body["batch"]
            return 200, {"batch": self.batch}
        return super().request(method, path, token, body)

    def superuser(self, method, path, body):
        if path.endswith("/auth-with-password"):
            self.password = self.password or body["password"]
            return (200, {"token": "admin"}) if body["password"] == self.password else (400, None)
        if method == "PATCH":
            assert path.endswith("/records/s2") and body["password"] == body["passwordConfirm"]
            self.password = self.password if self.ignores_change else body["password"]
            return 200, {"id": "s2"}
        return 200, {"items": [{"id": "s1", "email": "installer@example.com"},
                               {"id": "s2", "email": fixtures.ADMIN_EMAIL}]}


class FakeStack:
    def __init__(self, directory, answer=""):
        self.secrets_dir, self.answer, self.calls = Path(directory), answer, []

    def upsert_superuser(self, email, password):
        self.calls.append(("superuser", email))
        self.exposed = password

    def app_port(self):
        return 18090

    def exec(self, service, *command, **kwargs):
        self.calls.append((service, *command, json.loads(kwargs["stdin"])))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class Manifest(TempCase):
    def test_matches_the_canonical_generator(self):
        with patch.object(dataset, "load_profiles", return_value={"dataset_rows": {"small": 200}}), \
                patch.object(fixtures, "DATASETS", (200,)):
            self.assertEqual(fixtures.build_manifest(200), dataset.generate(self.dir / "data"))

    def test_canonical_and_single_host_profile_names(self):
        self.assertEqual([fixtures.profile_name(n) for n in fixtures.DATASETS],
                         ["small", "single-host-25000", "single-host-50000", "medium", "large"])

    def test_medium_is_the_canonical_200700_record_fixture(self):
        manifest = fixtures.build_manifest(100000)
        self.assertEqual((manifest["profile"], manifest["total_rows"]), ("medium", 200700))

    def test_digest_is_stable_and_depends_on_the_seed(self):
        first = fixtures.canonical_digest(fixtures.build_manifest(10000))
        self.assertEqual(first, fixtures.canonical_digest(fixtures.build_manifest(10000)))
        self.assertNotEqual(first, fixtures.canonical_digest(fixtures.build_manifest(10000, 7)))

    def test_unlisted_size_is_refused(self):
        with self.assertRaises(fixtures.FixtureError):
            fixtures.build_manifest(12300)


class Provision(TempCase):
    def provision(self, client):
        with patch.object(dataset, "load_profiles", return_value={"dataset_rows": {"small": 200}}), \
                patch.object(fixtures, "DATASETS", (200,)):
            self.stack = FakeStack(self.dir)
            return fixtures.provision(self.stack, fixtures.build_manifest(200), self.dir,
                                      client_factory=lambda port, seconds: client)

    def test_enables_batches_and_seeds_through_the_existing_seeder(self):
        client = SettingsClient()
        result = self.provision(client)
        self.assertEqual(client.batch, fixtures.BATCH_SETTINGS)
        self.assertEqual(len(client.records["bench_posts"]), 200)
        self.assertEqual(len(result["users"]), 200)
        self.assertEqual(set(result["superuser"]), {"email", "password"})

    def test_password_shown_on_the_command_line_is_replaced(self):
        client = SettingsClient()
        result = self.provision(client)
        self.assertNotEqual(self.stack.exposed, result["superuser"]["password"])
        self.assertEqual(client.password, result["superuser"]["password"])

    def test_a_password_that_was_not_replaced_stops_the_setup(self):
        client = SettingsClient()
        client.ignores_change = True
        with self.assertRaisesRegex(fixtures.FixtureError, "still works"):
            self.provision(client)

    def test_seeding_failure_is_reported(self):
        client = SettingsClient()
        client.bad_batch = True
        with self.assertRaisesRegex(fixtures.FixtureError, "identity mismatch"):
            self.provision(client)

    def test_setup_budget_scales_with_the_dataset(self):
        self.assertEqual(fixtures.setup_seconds(10000), 1080)
        self.assertEqual(fixtures.setup_seconds(100000), seed_ruxbase.MEDIUM_SETUP_MAX_SECONDS)


class Loadgen(TempCase):
    def check(self, answer):
        return fixtures.check(FakeStack(self.dir, answer), self.spec())

    def spec(self):
        return fixtures.admin_spec(["read_one"], 10000, SUPERUSER, "http://app:8090")

    def test_prepare_sends_the_selected_scenarios(self):
        stack = FakeStack(self.dir)
        fixtures.prepare(stack, self.spec())
        service, binary, command, spec = stack.calls[0]
        self.assertEqual((service, binary, command), ("loadgen", "/loadgen", "prepare"))
        self.assertEqual(spec["options"]["scenarios"], ["read_one"])

    def test_check_statuses(self):
        for status in ("PASS", "FAIL", "UNSUPPORTED"):
            answer = json.dumps({"status": "PASS", "checks": {"a": {"status": status, "detail": ""}}})
            self.assertEqual(self.check(answer)["status"], status)

    def test_failing_exit_still_reports_the_failed_probe(self):
        answer = json.dumps({"status": "FAIL", "checks": {"a": {"status": "FAIL", "detail": "leak"}}})
        result = self.check(CommandError("check", 1, "", answer))
        self.assertEqual((result["status"], result["checks"]["a"]["detail"]), ("FAIL", "leak"))

    def test_unusable_answers_never_pass(self):
        for answer in ("", "[]", '{"status":"PASS","checks":{}}',
                       '{"status":"PASS","checks":{"a":{"status":"MAYBE"}}}',
                       CommandTimeout("check timed out")):
            self.assertEqual(self.check(answer)["status"], "FAIL")

    def test_users_file_is_private(self):
        fixtures.install_users(FakeStack(self.dir), {"u": {}})
        mode = (self.dir / fixtures.USERS_FILE).stat().st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o600)

    def test_prepare_identity_ignores_tests_and_follows_code(self):
        (self.dir / "a.go").write_text("1")
        first = fixtures.loadgen_digest(self.dir)
        (self.dir / "a_test.go").write_text("1")
        self.assertEqual(fixtures.loadgen_digest(self.dir), first)
        (self.dir / "a.go").write_text("2")
        self.assertNotEqual(fixtures.loadgen_digest(self.dir), first)


if __name__ == "__main__":
    unittest.main()
