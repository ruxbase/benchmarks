"""TDD for the LOCAL_BARE_METAL_LAN platform lifecycle adapter (remote commands are faked)."""

import unittest

import local_lan_campaign as camp
import local_lan_lifecycle as lc

LAN = "10.99.0.61"
PROJECT = "rbbench-appwrite-lan3"
IMAGE = "sha256:" + "a" * 64
DIGEST = "b" * 64
COMPOSE = ["docker", "compose", "-p", PROJECT, "-f", "/r/base.yml", "-f", "/r/lan.yml"]


def verifier(platform):
    return None


def specs():
    return {
        "ruxbase": {"kind": "compose", "port": 18090, "project": "rb", "compose": COMPOSE,
                    "image_ids": [IMAGE], "service_count": 1, "verify": verifier},
        "supabase": {"kind": "compose", "port": 18080, "project": "sb", "compose": COMPOSE,
                     "image_ids": [IMAGE], "service_count": 1, "verify": verifier},
        "appwrite": {"kind": "compose", "port": 18080, "project": PROJECT, "compose": COMPOSE,
                     "image_ids": [IMAGE], "service_count": 2, "verify": verifier},
        "trailbase": {"kind": "unit", "port": 4000, "unit": "rbbench-trailbase-lan.service",
                      "control": ["systemctl"], "binary": "/home/az/lbm/trailbase/trail",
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
        remote = FakeRemote()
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

    def test_unit_control_is_exactly_the_configured_prefix_and_adds_no_sudo(self):
        remote = FakeRemote()
        lifecycle(remote).start("trailbase")
        self.assertEqual(remote.calls[-1], ["systemctl", "start", "rbbench-trailbase-lan.service"])
        self.assertNotIn("sudo", remote.calls[-1])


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
