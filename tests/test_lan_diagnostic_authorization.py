import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lan_diagnostic_authorization as lan

GIB = 1024**3
CPU = 10**9
MARKER = "owner-2026-12-21-lan-diagnostic"
IDENTITY = {"authorization_marker": MARKER, "machine_id": "0123456789abcdef0123456789abcdef",
            "lan_bind": "192.0.2.61"}
PROJECT = "rbbench-000000000004"


def containers(app_cpu=2 * CPU, app_mem=2 * GIB, pg_cpu=3 * CPU, pg_mem=4 * GIB,
               app_swap=None, pg_swap=None, parent=""):
    return [
        {"service": "app", "nano_cpus": app_cpu, "memory": app_mem,
         "memory_swap": app_mem if app_swap is None else app_swap, "cgroup_parent": parent},
        {"service": "postgres", "nano_cpus": pg_cpu, "memory": pg_mem,
         "memory_swap": pg_mem if pg_swap is None else pg_swap, "cgroup_parent": parent},
    ]


def env(marker=MARKER):
    return {lan.ENV_FLAG: marker}


class LimitsTest(unittest.TestCase):
    def test_accepts_the_5_cpu_6_gib_zero_swap_split(self):
        lan.check_limits(containers())

    def test_refuses_swap_above_zero(self):
        with self.assertRaisesRegex(ValueError, "swap"):
            lan.check_limits(containers(app_swap=4 * GIB))

    def test_refuses_a_cgroup_parent_that_is_not_the_recorded_envelope(self):
        with self.assertRaisesRegex(ValueError, "cgroup"):
            lan.check_limits(containers(parent="rbbenchbudget.slice"))

    def test_refuses_a_different_cpu_split(self):
        with self.assertRaisesRegex(ValueError, "limit"):
            lan.check_limits(containers(app_cpu=4 * CPU))

    def test_refuses_a_missing_service(self):
        with self.assertRaisesRegex(ValueError, "services"):
            lan.check_limits(containers()[:1])


class CheckTest(unittest.TestCase):
    def run_check(self, **overrides):
        kwargs = {"environ": env(), "shared": False, "machine_id": IDENTITY["machine_id"],
                  "containers": containers(), "identity": IDENTITY, "project": PROJECT}
        kwargs.update(overrides)
        return lan.check(**kwargs)

    def test_positive_case_passes(self):
        self.run_check()

    def test_refuses_without_the_owner_marker(self):
        with self.assertRaisesRegex(ValueError, "authorization marker"):
            self.run_check(environ=env(marker="wrong"))

    def test_refuses_a_shared_timing_envelope(self):
        with self.assertRaisesRegex(ValueError, "shared"):
            self.run_check(shared=True)

    def test_refuses_a_non_disposable_project_name(self):
        with self.assertRaisesRegex(ValueError, "rbbench"):
            self.run_check(project="production-db")

    def test_refuses_an_unpinned_host(self):
        with self.assertRaisesRegex(ValueError, "host identity"):
            self.run_check(machine_id="ffffffffffffffffffffffffffffffff")

    def test_refuses_limits_that_do_not_match(self):
        with self.assertRaisesRegex(ValueError, "limit"):
            self.run_check(containers=containers(pg_mem=8 * GIB))


class LazyContainersTest(unittest.TestCase):
    def test_marker_refusal_happens_before_containers_are_inspected(self):
        def inspect_must_not_run():
            raise AssertionError("containers were inspected before the marker check")
        with self.assertRaisesRegex(ValueError, "authorization marker"):
            lan.check(environ={}, shared=False, machine_id=IDENTITY["machine_id"],
                      containers=inspect_must_not_run, identity=IDENTITY, project=PROJECT)


class GuardOrderTest(unittest.TestCase):
    def test_guard_refuses_wrong_marker_without_inspecting_docker(self):
        import live_fixture_scan
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "host-identity.json"
            path.write_text(json.dumps(IDENTITY))
            with mock.patch.object(lan, "HOST_IDENTITY", path), \
                    mock.patch.object(lan, "read_machine_id", return_value=IDENTITY["machine_id"]), \
                    mock.patch.object(lan, "inspect_containers",
                                      side_effect=AssertionError("docker inspected before marker")):
                with self.assertRaisesRegex(ValueError, "authorization marker"):
                    live_fixture_scan.guard_medium(False, project=PROJECT,
                                                   environ={lan.ENV_FLAG: "wrong"})


class GuardDispatchTest(unittest.TestCase):
    def test_lan_flag_without_pinned_identity_never_falls_back_to_vps(self):
        import live_fixture_scan
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(lan, "HOST_IDENTITY", Path(d) / "absent-host-identity.json"):
            with self.assertRaisesRegex(ValueError, "LAN diagnostic seed refused"):
                live_fixture_scan.guard_medium(False, project=PROJECT,
                                               environ={lan.ENV_FLAG: "anything"})


class ParseInspectTest(unittest.TestCase):
    def test_maps_docker_inspect_fields(self):
        inspect = [{"Name": "/rbbench-000000000004-app-1", "Config": {"Labels": {
                       "com.docker.compose.service": "app"}},
                    "HostConfig": {"NanoCpus": 2 * CPU, "Memory": 2 * GIB, "MemorySwap": 2 * GIB,
                                   "CgroupParent": ""}}]
        self.assertEqual(lan.parse_inspect(inspect), [
            {"service": "app", "nano_cpus": 2 * CPU, "memory": 2 * GIB,
             "memory_swap": 2 * GIB, "cgroup_parent": ""}])


class IdentityTest(unittest.TestCase):
    def test_missing_identity_file_refuses(self):
        with self.assertRaisesRegex(ValueError, "no pinned"):
            lan.load_identity(Path(tempfile.gettempdir()) / "absent-lan-identity.json")

    def test_loads_a_present_identity(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "host-identity.json"
            path.write_text(json.dumps(IDENTITY))
            self.assertEqual(lan.load_identity(path)["lan_bind"], "192.0.2.61")


if __name__ == "__main__":
    unittest.main()
