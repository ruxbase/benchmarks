"""TDD for the LOCAL_BARE_METAL_LAN Appwrite profile.

Covers the official 20-service topology, digest pins, interim per-service limits inside the
common envelope, the local admission contract, the non-root installer and private outputs.
The GitHub-hosted CI guards are exercised separately and must stay in force.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import local_lan_appwrite as la
import seed_appwrite as app

MIB = 1024 * 1024
GATEWAY_PORTS = {("traefik", "18080", "80"), ("traefik", "18443", "443"),
                 ("traefik", "18883", "8883"), ("traefik", "18084", "8084")}


def pinned_model(*, extra_ports=()):
    """A rendered model shaped like `docker compose config` output for the pinned topology."""
    requested = la.requested_images()
    services = {}
    for name in la.expected_services():
        cpus, mib = la.LIMITS[name]
        services[name] = {"image": la.pinned_ref(requested[name]), "cpus": cpus,
                          "mem_limit": mib * MIB, "memswap_limit": mib * MIB}
    services["traefik"]["ports"] = [
        {"host_ip": "127.0.0.1", "published": "18080", "target": 80, "protocol": "tcp"},
        {"host_ip": "127.0.0.1", "published": "18443", "target": 443, "protocol": "tcp"},
        {"host_ip": "127.0.0.1", "published": "18883", "target": 8883, "protocol": "tcp"},
        {"host_ip": "127.0.0.1", "published": "18084", "target": 8084, "protocol": "tcp"},
    ]
    for name, port in extra_ports:
        services[name]["ports"] = [port]
    return {"services": services}


class TopologyTests(unittest.TestCase):
    def test_expected_topology_is_the_twenty_official_services(self):
        self.assertEqual(len(la.expected_services()), 20)
        self.assertEqual(set(la.LIMITS), la.expected_services())

    def test_every_expected_service_has_a_locked_digest(self):
        for name, ref in la.requested_images().items():
            with self.subTest(service=name):
                self.assertTrue(la.pinned_ref(ref).startswith(ref + "@sha256:"))

    def test_unlocked_image_is_refused(self):
        with self.assertRaises(ValueError):
            la.pinned_ref("traefik:latest")

    def test_interim_limits_fit_the_common_envelope(self):
        self.assertLessEqual(sum(cpus for cpus, _ in la.LIMITS.values()), la.CPU_CEILING)
        self.assertLessEqual(sum(mib for _, mib in la.LIMITS.values()), la.MEMORY_CEILING_MIB)

    def test_image_overlay_pins_every_service_to_its_admitted_digest(self):
        text = la.image_overlay(la.requested_images())
        for name, ref in la.requested_images().items():
            with self.subTest(service=name):
                self.assertIn(f'    image: "{la.pinned_ref(ref)}"', text)

    def test_image_overlay_refuses_a_service_that_asks_for_a_different_image(self):
        images = dict(la.requested_images(), traefik="traefik:latest")
        with self.assertRaises(ValueError):
            la.image_overlay(images)

    def test_image_overlay_refuses_a_missing_or_extra_service(self):
        images = dict(la.requested_images())
        images.pop("redis")
        with self.assertRaises(ValueError):
            la.image_overlay(images)
        with self.assertRaises(ValueError):
            la.image_overlay(dict(la.requested_images(), extra="redis:7.4.7-alpine"))


class PinnedModelTests(unittest.TestCase):
    def test_valid_pinned_model_passes_and_reports_totals(self):
        summary = la.check_pinned_model(pinned_model())
        self.assertEqual(summary["services"], 20)
        self.assertLessEqual(summary["cpus"], la.CPU_CEILING)

    def test_a_service_running_an_unpinned_image_is_refused(self):
        model = pinned_model()
        model["services"]["redis"]["image"] = "redis:7.4.7-alpine"
        with self.assertRaises(ValueError):
            la.check_pinned_model(model)

    def test_a_missing_service_is_refused(self):
        model = pinned_model()
        model["services"].pop("postgresql")
        with self.assertRaises(ValueError):
            la.check_pinned_model(model)

    def test_a_database_port_published_on_any_address_is_refused(self):
        model = pinned_model(extra_ports=[("postgresql", {"host_ip": "0.0.0.0", "published": "5432",
                                                          "target": 5432, "protocol": "tcp"})])
        with self.assertRaises(ValueError):
            la.check_pinned_model(model)

    def test_loopback_database_publication_is_still_refused(self):
        model = pinned_model(extra_ports=[("redis", {"host_ip": "127.0.0.1", "published": "6379",
                                                     "target": 6379, "protocol": "tcp"})])
        with self.assertRaises(ValueError):
            la.check_pinned_model(model)

    def test_swap_or_missing_memory_limit_is_refused(self):
        model = pinned_model()
        model["services"]["clickhouse"]["memswap_limit"] = model["services"]["clickhouse"]["mem_limit"] * 2
        with self.assertRaises(ValueError):
            la.check_pinned_model(model)
        model = pinned_model()
        model["services"]["clickhouse"].pop("mem_limit")
        with self.assertRaises(ValueError):
            la.check_pinned_model(model)

    def test_limits_above_the_envelope_are_refused(self):
        model = pinned_model()
        model["services"]["postgresql"]["mem_limit"] = 7 * 1024 * MIB
        model["services"]["postgresql"]["memswap_limit"] = 7 * 1024 * MIB
        with self.assertRaises(ValueError):
            la.check_pinned_model(model)

    def test_string_numbers_from_compose_config_are_accepted(self):
        model = pinned_model()
        model["services"]["redis"]["mem_limit"] = str(128 * MIB)
        model["services"]["redis"]["memswap_limit"] = str(128 * MIB)
        self.assertEqual(la.check_pinned_model(model)["services"], 20)


class InterimLimitsTests(unittest.TestCase):
    def test_limits_override_sets_cpu_and_zero_swap_for_every_service(self):
        text = la.limits_overlay()
        for name, (_, mib) in la.LIMITS.items():
            with self.subTest(service=name):
                self.assertIn(f"  {name}:\n", text)
                self.assertIn(f"    memswap_limit: {mib}m", text)
        self.assertNotIn("ports:", text)


class ApprovedMemoryAdjustmentTests(unittest.TestCase):
    """Owner-approved redistribution inside the unchanged 5 CPU / 6144 MiB envelope (2026-12-17)."""

    def test_api_and_task_containers_carry_the_approved_memory(self):
        self.assertEqual(la.LIMITS["appwrite"], (0.5, 1024))
        for name in ("appwrite-task-interval", "appwrite-task-maintenance", "appwrite-task-scheduler"):
            with self.subTest(service=name):
                self.assertEqual(la.LIMITS[name], (0.05, 256))

    def test_exiftool_keeps_its_warm_up_memory_and_other_services_are_unchanged(self):
        self.assertEqual(la.LIMITS["appwrite-exiftool"], (0.1, 128))
        self.assertEqual(la.LIMITS["postgresql"], (1.0, 1024))

    def test_totals_are_6016_mib_and_4_10_cpus_inside_the_ceiling(self):
        memory = sum(mib for _, mib in la.LIMITS.values())
        cpus = round(sum(cpu for cpu, _ in la.LIMITS.values()), 2)
        self.assertEqual(memory, 6016)
        self.assertEqual(cpus, 4.10)
        self.assertLessEqual(memory, la.MEMORY_CEILING_MIB)
        self.assertLessEqual(cpus, la.CPU_CEILING)


class InstallerTests(unittest.TestCase):
    def args(self, **overrides):
        options = {"folder": Path("/private/appwrite"), "uid": 1000, "gid": 1000, "docker_gid": 104,
                   "installer_ref": la.installer_ref()}
        options.update(overrides)
        return la.installer_args(**options)

    def test_installer_runs_as_the_invoking_user_with_only_the_docker_group(self):
        args = self.args()
        self.assertEqual(args[args.index("--user") + 1], "1000:1000")
        self.assertEqual(args[args.index("--group-add") + 1], "104")

    def test_installer_uses_the_official_noninteractive_postgresql_combined_flags(self):
        args = self.args()
        for flag in ("--interactive=N", "--no-start=true", "--database=postgresql", "--topology=combined",
                     "--http-port=127.0.0.1:18080", "--https-port=127.0.0.1:18443", "DO_NOT_TRACK=1",
                     "_APP_VERSION=2.8.0"):
            with self.subTest(flag=flag):
                self.assertIn(flag, args)

    def test_installer_image_is_the_pinned_digest(self):
        self.assertIn(la.installer_ref(), self.args())
        self.assertTrue(la.installer_ref().startswith("appwrite/appwrite:2.8.0@sha256:"))

    def test_root_installer_is_refused(self):
        with self.assertRaises(ValueError):
            self.args(uid=0)
        with self.assertRaises(ValueError):
            self.args(gid=0)


class AdmissionTests(unittest.TestCase):
    def admit(self, **overrides):
        options = {"profile": la.PROFILE, "project": la.PROJECT, "objects": [], "running": [],
                   "busy_ports": []}
        options.update(overrides)
        return la.check_admission(**options)

    def test_fresh_dedicated_project_with_explicit_profile_is_admitted(self):
        self.assertIsNone(self.admit())

    def test_missing_explicit_local_profile_is_refused(self):
        with self.assertRaises(ValueError):
            self.admit(profile="SHARED_ENVELOPE")

    def test_project_outside_the_benchmark_namespace_is_refused(self):
        with self.assertRaises(ValueError):
            self.admit(project="production-appwrite")

    def test_existing_project_containers_volumes_or_networks_are_refused(self):
        with self.assertRaises(ValueError):
            self.admit(objects=["rbbench-appwrite-lan_appdata"])

    def test_another_platform_running_at_the_same_time_is_refused(self):
        with self.assertRaises(ValueError):
            self.admit(running=["rbbench-375d5470ea20"])

    def test_busy_approved_port_is_refused(self):
        with self.assertRaises(ValueError):
            self.admit(busy_ports=[18080])

    def test_project_objects_are_matched_by_exact_compose_prefix(self):
        listing = ["rbbench-appwrite-lan_pgdata", "rbbench-appwrite-lan2_pgdata", "other_pgdata"]
        self.assertEqual(la.project_volumes(listing, "rbbench-appwrite-lan"), ["rbbench-appwrite-lan_pgdata"])


class PrivateOutputTests(unittest.TestCase):
    def make_outputs(self, folder):
        for name in la.official.GENERATED_FILES:
            (folder / name).write_text("x", encoding="utf-8")
            os.chmod(folder / name, 0o644)

    def test_outputs_are_verified_without_privilege_and_env_becomes_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.make_outputs(folder)
            result = la.verify_outputs(folder)
            self.assertEqual(result["files_verified"], 4)
            self.assertEqual(oct((folder / ".env").stat().st_mode & 0o777), "0o600")

    def test_output_owned_by_another_user_is_refused_without_chown(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.make_outputs(folder)
            with mock.patch.object(la.os, "getuid", return_value=os.getuid() + 1):
                with self.assertRaises(ValueError):
                    la.verify_outputs(folder)

    def test_symlinked_output_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.make_outputs(folder)
            (folder / ".env").unlink()
            (folder / ".env").symlink_to(folder / "docker-compose.yml")
            with self.assertRaises(ValueError):
                la.verify_outputs(folder)

    def test_hardlinked_output_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.make_outputs(folder)
            os.link(folder / ".env", folder / "alias")
            with self.assertRaises(ValueError):
                la.verify_outputs(folder)


class MediumAdmissionTests(unittest.TestCase):
    def test_local_profile_admits_medium_seed_without_ci_provenance(self):
        admit = la.medium_admission()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("live_fixture_scan.guard_medium") as ci_guard:
            admit()
        ci_guard.assert_not_called()

    def test_shared_envelope_flag_is_refused_for_the_local_profile(self):
        admit = la.medium_admission()
        with mock.patch.dict(os.environ, {"BENCH_SHARED_ENVELOPE": "true"}, clear=True):
            with self.assertRaises(ValueError):
                admit()

    def test_ci_guard_remains_in_force_for_the_official_path(self):
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            app.seed(mock.Mock(), {"post_count": 1, "seed": 42, "profile": "medium"}, "key", {},
                     medium_seed_only=True)


class CredentialFileTests(unittest.TestCase):
    def test_ordinary_user_logins_are_written_once_with_owner_only_mode(self):
        users = [{"id": "u1", "email": "a@example.invalid"}, {"id": "u2", "email": "b@example.invalid"}]
        passwords = {"u1": "p1", "u2": "p2"}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "users.local.json")
            app.write_credentials(path, users, passwords)
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
            with self.assertRaises(FileExistsError):
                app.write_credentials(path, users, passwords)


class ReadinessAndRuntimeEvidenceTests(unittest.TestCase):
    def test_readiness_records_each_attempt_outcome_without_bodies(self):
        outcomes = [(503, None, []), ConnectionRefusedError(), (200, {"version": app.RELEASE}, [])]

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, *args, **kwargs):
                outcome = outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

        diagnostics = []
        with mock.patch.object(la.app, "Client", FakeClient), mock.patch.object(la.time, "sleep"):
            la.wait_ready(18080, seconds=60, diagnostics=diagnostics)
        self.assertEqual([d["outcome"] for d in diagnostics], ["503", "ConnectionRefusedError", "200"])

    def test_readiness_attempt_budget_covers_a_slow_first_boot_response(self):
        # The API logged its first /v1/health/version as 5.02 s on the SUT, longer than the old 5 s budget.
        budgets = []

        class FakeClient:
            def __init__(self, port, project, seconds):
                budgets.append(seconds)

            def request(self, *args, **kwargs):
                return 200, {"version": app.RELEASE}, []

        with mock.patch.object(la.app, "Client", FakeClient):
            la.wait_ready(18080, seconds=60, diagnostics=[])
        self.assertGreaterEqual(min(budgets), 20)

    def test_readiness_failure_has_a_fixed_reason(self):
        with self.assertRaises(ValueError) as caught:
            la.wait_ready(18080, seconds=0, diagnostics=[])
        self.assertEqual(str(caught.exception), "official API readiness deadline exceeded")

    def test_runtime_observation_keeps_restart_counts_and_drops_environment(self):
        inspected = [{"Id": "abc", "Image": "sha256:" + "a" * 64, "RestartCount": 3,
                      "Config": {"Image": "redis:x@sha256:" + "b" * 64,
                                 "Labels": {"com.docker.compose.service": "redis"},
                                 "Env": ["SECRET=do-not-keep"]},
                      "State": {"Status": "restarting", "OOMKilled": True},
                      "HostConfig": {"Memory": 0, "MemorySwap": 0, "NanoCpus": 0, "CgroupParent": "",
                                     "PortBindings": {}}}]
        with mock.patch.object(la, "_docker_lines", return_value=["abc"]), \
                mock.patch.object(la.official, "cmd", return_value=json.dumps(inspected)):
            rows = la.observe_runtime("rbbench-appwrite-lan")
        self.assertEqual(rows[0]["restart_count"], 3)
        self.assertTrue(rows[0]["oom_killed"])
        self.assertNotIn("SECRET", json.dumps(rows))


class HelperSizingTests(unittest.TestCase):
    def test_exiftool_server_limit_covers_its_observed_warm_up_footprint(self):
        # Probed on the SUT: 64 MiB was OOM-killed during warm-up; 128 MiB starts and serves /ready.
        self.assertGreaterEqual(la.LIMITS["appwrite-exiftool"][1], 128)

    def test_a_fresh_project_name_is_allowed_for_a_retry(self):
        self.assertIsNone(la.check_admission(profile=la.PROFILE, project="rbbench-appwrite-lan2",
                                             objects=[], running=[], busy_ports=[]))


if __name__ == "__main__":
    unittest.main()
