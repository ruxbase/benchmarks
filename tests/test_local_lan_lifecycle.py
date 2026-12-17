"""TDD for the LOCAL_BARE_METAL_LAN platform lifecycle adapter (remote commands are faked)."""

import json
import unittest

import local_lan_campaign as camp
import local_lan_lifecycle as lc

LAN = "10.99.0.61"
PROJECT = "rbbench-appwrite-lan3"
IMAGE = "sha256:" + "a" * 64
DIGEST = "b" * 64
BASE_COMPOSE = ["docker", "compose", "-p", PROJECT, "-f", "/r/base.yml"]


def verifier(platform):
    return None


OVERRIDE = {"bench_dir": "/r/bench", "path": "/r/lan.override.yml"}
RENDERED_TWO_SERVICES = json.dumps({"override_sha256": DIGEST, "services": {
    "app": {"cgroup_parent": "rbbenchbudget.slice", "ports": [{"host_ip": LAN, "published": "18080", "target": 8080}]},
    "db": {"cgroup_parent": "rbbenchbudget.slice", "ports": []}}})


def specs():
    return {
        "ruxbase": {"kind": "compose", "port": 18090, "project": "rb", "compose": BASE_COMPOSE,
                    "image_ids": [IMAGE], "service_count": 1, "verify": verifier, "lan_override": OVERRIDE},
        "supabase": {"kind": "compose", "port": 18080, "project": "sb", "compose": BASE_COMPOSE,
                     "image_ids": [IMAGE], "service_count": 1, "verify": verifier, "lan_override": OVERRIDE},
        "appwrite": {"kind": "compose", "port": 18080, "project": PROJECT, "compose": BASE_COMPOSE,
                     "image_ids": [IMAGE], "service_count": 2, "verify": verifier, "lan_override": OVERRIDE},
        "trailbase": {"kind": "unit", "port": 4000, "unit": "rbbench-trailbase-lan.service",
                      "control": list(lc.OWNER_CONTROL), "binary": "/home/az/lbm/trailbase/trail",
                      "binary_sha256": DIGEST, "verify": verifier},
    }


class FakeRemote:
    """Returns canned output per argv; records every argv it was asked to run."""

    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    def __call__(self, argv, stdin=None):
        self.calls.append(list(argv))
        for prefix, output in self.answers.items():
            if tuple(argv[:len(prefix)]) == prefix:
                return output
        return ""


def lifecycle(remote=None, connect=None):
    return lc.LanLifecycle(specs(), lan_ip=LAN, remote=remote or FakeRemote(), connect=connect)


class StartStopTests(unittest.TestCase):
    def test_compose_stop_and_start_never_remove_volumes_or_networks(self):
        remote = FakeRemote({("python3",): RENDERED_TWO_SERVICES})
        adapter = lifecycle(remote)
        adapter.stop("appwrite")
        adapter.start("appwrite")
        for argv in remote.calls:
            self.assertNotIn("down", argv)
            self.assertNotIn("-v", argv)
            self.assertNotIn("rm", argv)
        self.assertEqual(remote.calls[0][-1], "stop")
        up_calls = [argv for argv in remote.calls if argv[-2:] == ["up", "-d"]]
        self.assertEqual(len(up_calls), 1)

    def test_unit_start_uses_only_the_owner_sudoers_control_prefix(self):
        remote = FakeRemote()
        lifecycle(remote).start("trailbase")
        self.assertEqual(remote.calls[-1], ["sudo", "-n", "/usr/bin/systemctl", "start", "rbbench-trailbase-lan.service"])

    def test_compose_start_refuses_a_merged_model_that_binds_loopback_before_up(self):
        loopback = json.loads(RENDERED_TWO_SERVICES)
        loopback["services"]["app"]["ports"][0]["host_ip"] = "127.0.0.1"
        remote = FakeRemote({("python3",): json.dumps(loopback)})
        with self.assertRaisesRegex(ValueError, "outside the LAN address"):
            lifecycle(remote).start("appwrite")
        self.assertFalse(any(argv[-2:] == ["up", "-d"] for argv in remote.calls))

    def test_compose_start_renders_the_override_before_it_runs_up_with_that_override(self):
        remote = FakeRemote({("python3",): RENDERED_TWO_SERVICES})
        lifecycle(remote).start("appwrite")
        render, up = remote.calls[0], remote.calls[-1]
        self.assertEqual(render[:2], ["python3", "-c"])
        self.assertEqual(up[-4:], ["-f", "/r/lan.override.yml", "up", "-d"])

    def test_preflight_refuses_any_control_prefix_other_than_the_owner_sudoers_rule(self):
        bad = specs()
        bad["trailbase"]["control"] = ["systemctl"]
        with self.assertRaisesRegex(ValueError, "owner-approved"):
            lc.LanLifecycle(bad, lan_ip=LAN, remote=FakeRemote())

    def test_preflight_refuses_a_native_unit_other_than_the_trailbase_unit(self):
        bad = specs()
        bad["trailbase"]["unit"] = "ssh.service"
        with self.assertRaisesRegex(ValueError, "owner-approved unit"):
            lc.LanLifecycle(bad, lan_ip=LAN, remote=FakeRemote())

    def test_preflight_refuses_a_compose_platform_without_a_lan_override_location(self):
        bad = specs()
        del bad["ruxbase"]["lan_override"]
        with self.assertRaisesRegex(ValueError, "LAN override location missing"):
            lc.LanLifecycle(bad, lan_ip=LAN, remote=FakeRemote())


class VerificationTests(unittest.TestCase):
    def slice_answers(self, cpu="500000 100000", memory="6442450944", swap="0"):
        return {("cat", "/sys/fs/cgroup/rbbenchbudget.slice/cpu.max"): cpu + "\n",
                ("cat", "/sys/fs/cgroup/rbbenchbudget.slice/memory.max"): memory + "\n",
                ("cat", "/sys/fs/cgroup/rbbenchbudget.slice/memory.swap.max"): swap + "\n"}

    def test_slice_values_must_match_exactly(self):
        lifecycle(FakeRemote(self.slice_answers())).verify_slice()
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote(self.slice_answers(swap="1073741824"))).verify_slice()

    def test_compose_identity_refuses_an_unexpected_image(self):
        answers = {("docker", "ps"): "c1\nc2\n", ("docker", "inspect"): f"{IMAGE}\nsha256:{'c' * 64}\n"}
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote(answers)).verify_identity("appwrite")

    def test_compose_identity_refuses_the_wrong_container_count(self):
        answers = {("docker", "ps"): "c1\n", ("docker", "inspect"): f"{IMAGE}\n"}
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote(answers)).verify_identity("appwrite")

    def test_native_identity_refuses_a_different_binary(self):
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote({("sha256sum",): "c" * 64 + "  /home/az/lbm/trailbase/trail\n"})).verify_identity("trailbase")

    def test_placement_refuses_a_container_outside_the_slice(self):
        answers = {("docker", "ps"): "c1\n", ("docker", "inspect", "-f", "{{.HostConfig.CgroupParent}}"): "system.slice\n"}
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote(answers)).verify_placement("appwrite")

    def test_native_placement_requires_the_unit_cgroup(self):
        answers = {("systemctl", "show"): "4242\n", ("cat", "/proc/4242/cgroup"): "0::/user.slice/x.scope\n"}
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote(answers)).verify_placement("trailbase")


class ContainmentTests(unittest.TestCase):
    def test_own_endpoint_closed_is_a_platform_problem(self):
        result = lifecycle(connect=lambda h, p: False).contained("ruxbase")
        self.assertEqual(result["platform"], ["approved port 18090 not reachable"])
        self.assertEqual(result["shared"], [])

    def test_another_platform_answering_is_shared(self):
        open_ports = {18090, 4000}
        result = lifecycle(connect=lambda h, p: p in open_ports).contained("ruxbase")
        self.assertEqual(result["platform"], [])
        self.assertTrue(any("trailbase answers on 4000" in item for item in result["shared"]))

    def test_a_reachable_database_port_is_shared(self):
        open_ports = {18090, 5432}
        result = lifecycle(connect=lambda h, p: p in open_ports).contained("ruxbase")
        self.assertIn("forbidden port 5432 reachable", result["shared"])

    def test_clean_containment_has_no_problems(self):
        result = lifecycle(connect=lambda h, p: p == 18090).contained("ruxbase")
        self.assertEqual(result, {"platform": [], "shared": []})


class PreflightTests(unittest.TestCase):
    def test_complete_specs_pass(self):
        self.assertTrue(lc.preflight(specs()))

    def test_missing_fixture_verifier_refuses_before_touching_the_sut(self):
        broken = specs()
        broken["supabase"]["verify"] = None
        with self.assertRaises(ValueError) as caught:
            lc.preflight(broken)
        self.assertIn("fixture verifier not wired", str(caught.exception))

    def test_missing_platform_or_unknown_kind_is_refused(self):
        partial = specs()
        del partial["trailbase"]
        with self.assertRaises(ValueError):
            lc.preflight(partial)
        odd = specs()
        odd["ruxbase"]["kind"] = "shell"
        with self.assertRaises(ValueError):
            lc.preflight(odd)

    def test_native_unit_without_a_systemctl_control_prefix_is_refused(self):
        bad = specs()
        bad["trailbase"]["control"] = []
        with self.assertRaises(ValueError):
            lc.preflight(bad)

    def test_privileged_port_is_refused(self):
        bad = specs()
        bad["ruxbase"]["port"] = 80
        with self.assertRaises(ValueError):
            lc.preflight(bad)


class RuntimeBindingsTests(unittest.TestCase):
    def test_compose_runtime_bindings_must_sit_on_the_lan_address(self):
        inspected = json.dumps({"18080/tcp": [{"HostIp": LAN, "HostPort": "18080"}]})
        remote = FakeRemote({("docker", "ps"): "c1\n", ("docker", "inspect"): inspected + "\n"})
        lifecycle(remote).verify_bindings("appwrite")

    def test_compose_runtime_loopback_binding_is_refused(self):
        inspected = json.dumps({"18080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18080"}]})
        remote = FakeRemote({("docker", "ps"): "c1\n", ("docker", "inspect"): inspected + "\n"})
        with self.assertRaisesRegex(ValueError, "outside the LAN address"):
            lifecycle(remote).verify_bindings("appwrite")

    def test_native_listener_must_be_the_lan_address_only(self):
        remote = FakeRemote({("ss",): f"LISTEN 0 4096 {LAN}:4000 0.0.0.0:*\n"})
        lifecycle(remote).verify_bindings("trailbase")

    def test_native_wildcard_listener_is_refused(self):
        remote = FakeRemote({("ss",): "LISTEN 0 4096 0.0.0.0:4000 0.0.0.0:*\n"})
        with self.assertRaises(ValueError):
            lifecycle(remote).verify_bindings("trailbase")


class ReadinessTests(unittest.TestCase):
    def test_wait_ready_returns_once_the_endpoint_accepts_connections(self):
        answers = iter([False, False, True])
        slept = []
        lifecycle(connect=lambda h, p: next(answers)).wait_ready(
            "ruxbase", timeout=60, poll=2, sleep=slept.append, clock=lambda: 0.0)
        self.assertEqual(slept, [2, 2])

    def test_wait_ready_refuses_once_the_bound_expires(self):
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        with self.assertRaisesRegex(ValueError, "did not accept connections within 6 s"):
            lifecycle(connect=lambda h, p: False).wait_ready(
                "ruxbase", timeout=6, poll=2, sleep=sleep, clock=lambda: now[0])


if __name__ == "__main__":
    unittest.main()


class ReviewFindingLifecycleTests(unittest.TestCase):
    def test_a_platform_sharing_its_port_with_the_active_one_is_not_flagged(self):
        result = lifecycle(connect=lambda h, p: p == 18080).contained("supabase")
        self.assertEqual(result["platform"], [])
        self.assertFalse(any("answers on 18080" in item for item in result["shared"]))

    def test_another_platform_on_a_distinct_port_still_answering_is_shared(self):
        result = lifecycle(connect=lambda h, p: p == 18080).contained("ruxbase")
        self.assertTrue(any("answers on 18080" in item for item in result["shared"]))

    def test_compose_placement_checks_the_runtime_cgroup_not_the_configured_parent(self):
        answers = {("docker", "ps"): "c1\n", ("docker", "inspect", "-f", "{{.State.Pid}}"): "4242\n",
                   ("cat", "/proc/4242/cgroup"): "0::/system.slice/docker-c1.scope\n"}
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote(answers)).verify_placement("appwrite")
        inside = dict(answers)
        inside[("cat", "/proc/4242/cgroup")] = "0::/rbbenchbudget.slice/docker-c1.scope\n"
        lifecycle(FakeRemote(inside)).verify_placement("appwrite")

    def test_stopped_check_refuses_a_running_compose_project(self):
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote({("docker", "ps"): "c1\n"})).verify_stopped("appwrite")
        lifecycle(FakeRemote({("docker", "ps"): ""})).verify_stopped("appwrite")

    def test_stopped_check_refuses_an_active_native_unit(self):
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote({("systemctl", "show"): "active\n"})).verify_stopped("trailbase")
        lifecycle(FakeRemote({("systemctl", "show"): "inactive\n"})).verify_stopped("trailbase")
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote({("systemctl", "show"): "deactivating\n"})).verify_stopped("trailbase")

    def test_native_pid_is_resolved_at_runtime_and_refused_when_absent(self):
        self.assertEqual(lifecycle(FakeRemote({("systemctl", "show"): "4242\n"})).native_pid("trailbase"), 4242)
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote({("systemctl", "show"): "0\n"})).native_pid("trailbase")
        with self.assertRaises(ValueError):
            lifecycle(FakeRemote()).native_pid("appwrite")  # compose platforms have no native process

    def test_constructing_the_adapter_refuses_an_unverified_platform(self):
        broken = specs()
        broken["supabase"]["verify"] = None
        with self.assertRaises(ValueError):
            lc.LanLifecycle(broken, lan_ip=LAN, remote=FakeRemote())
