"""LAN start path: the override is rendered on the SUT, checked before `up -d`, and re-checked at runtime."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import local_lan_start as ls

REPO = Path(__file__).resolve().parents[1]
LAN = "10.99.0.61"  # RFC1918 placeholder; the real LAN address never enters the repository
PORT = 18090
SLICE = "rbbenchbudget.slice"

BASE_MODEL = {"services": {
    "app": {"ports": [{"host_ip": "127.0.0.1", "published": "18090", "target": 8080, "protocol": "tcp"}],
            "cpus": 1.0, "mem_limit": 1073741824, "memswap_limit": 1073741824},
    "postgres": {"cpus": 1.0, "mem_limit": 1073741824, "memswap_limit": 1073741824},
}}
EFFECTIVE_MODEL = {"services": {
    "app": {"cgroup_parent": SLICE, "ports": [{"host_ip": LAN, "published": "18090", "target": 8080}]},
    "postgres": {"cgroup_parent": SLICE},
}}
FAKE_DOCKER = """#!/usr/bin/env python3
import os, sys
merged = sys.argv.count("-f") > 1
with open(os.environ["FAKE_EFFECTIVE" if merged else "FAKE_BASE"], encoding="utf-8") as fp:
    sys.stdout.write(fp.read())
"""


def spec_for(tmp):
    return {"compose": ["docker", "compose", "-p", "proj", "-f", str(tmp / "docker-compose.yml")],
            "lan_override": {"bench_dir": str(REPO), "path": str(tmp / "lan.override.yml")}}


class EffectiveModelTests(unittest.TestCase):
    GOOD = {"services": {"app": {"cgroup_parent": SLICE, "ports": [{"host_ip": LAN, "published": "18090",
                                                                     "target": 8080}]},
                         "postgres": {"cgroup_parent": SLICE}}}

    def check(self, summary):
        return ls.check_effective(summary, lan_address=LAN, endpoint_port=PORT, expected_services=2)

    def test_the_approved_shape_passes(self):
        self.assertEqual(self.check(self.GOOD), {"services": 2, "endpoint_bindings": 1})

    def test_a_loopback_publish_is_refused(self):
        bad = json.loads(json.dumps(self.GOOD))
        bad["services"]["app"]["ports"][0]["host_ip"] = "127.0.0.1"
        with self.assertRaisesRegex(ValueError, "outside the LAN address"):
            self.check(bad)

    def test_an_all_interfaces_publish_with_no_host_ip_is_refused(self):
        bad = json.loads(json.dumps(self.GOOD))
        bad["services"]["app"]["ports"][0]["host_ip"] = ""
        with self.assertRaisesRegex(ValueError, "outside the LAN address"):
            self.check(bad)

    def test_a_service_outside_the_slice_is_refused(self):
        bad = json.loads(json.dumps(self.GOOD))
        del bad["services"]["postgres"]["cgroup_parent"]
        with self.assertRaisesRegex(ValueError, "outside the shared slice"):
            self.check(bad)

    def test_a_second_published_binding_is_refused(self):
        bad = json.loads(json.dumps(self.GOOD))
        bad["services"]["postgres"]["ports"] = [{"host_ip": LAN, "published": "5432", "target": 5432}]
        with self.assertRaisesRegex(ValueError, "unapproved port"):
            self.check(bad)

    def test_a_missing_endpoint_publish_is_refused(self):
        bad = json.loads(json.dumps(self.GOOD))
        bad["services"]["app"]["ports"] = []
        with self.assertRaisesRegex(ValueError, "exactly once"):
            self.check(bad)

    def test_a_service_count_other_than_the_locked_set_is_refused(self):
        with self.assertRaisesRegex(ValueError, "locked set"):
            ls.check_effective(self.GOOD, lan_address=LAN, endpoint_port=PORT, expected_services=3)


class StartArgvTests(unittest.TestCase):
    def test_override_is_the_last_compose_file_and_nothing_is_removed(self):
        spec = {"compose": ["docker", "compose", "-p", "proj", "-f", "/run/base.yml"]}
        argv = ls.start_argv(spec, "/run/lan.override.yml")
        self.assertEqual(argv, ["docker", "compose", "-p", "proj", "-f", "/run/base.yml",
                                "-f", "/run/lan.override.yml", "up", "-d"])
        for forbidden in ("down", "rm", "-v", "--volumes"):
            self.assertNotIn(forbidden, argv)


class RuntimeBindingTests(unittest.TestCase):
    def test_one_lan_binding_on_the_endpoint_port_is_accepted(self):
        inspected = [{"18090/tcp": [{"HostIp": LAN, "HostPort": "18090"}]}, {"5432/tcp": None}]
        self.assertEqual(ls.check_runtime_bindings(inspected, lan_address=LAN, endpoint_port=PORT),
                         {"endpoint_bindings": 1})

    def test_a_loopback_runtime_binding_is_refused(self):
        inspected = [{"18090/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18090"}]}]
        with self.assertRaisesRegex(ValueError, "outside the LAN address"):
            ls.check_runtime_bindings(inspected, lan_address=LAN, endpoint_port=PORT)

    def test_a_wildcard_runtime_binding_is_refused(self):
        inspected = [{"18090/tcp": [{"HostIp": "0.0.0.0", "HostPort": "18090"}]}]
        with self.assertRaisesRegex(ValueError, "outside the LAN address"):
            ls.check_runtime_bindings(inspected, lan_address=LAN, endpoint_port=PORT)

    def test_no_runtime_binding_is_refused(self):
        with self.assertRaisesRegex(ValueError, "exactly once"):
            ls.check_runtime_bindings([{"18090/tcp": None}], lan_address=LAN, endpoint_port=PORT)


class NativeListenerTests(unittest.TestCase):
    def test_a_listener_on_the_lan_address_only_is_accepted(self):
        listing = f"LISTEN 0 4096 {LAN}:4000 0.0.0.0:*\n"
        self.assertEqual(ls.check_native_listener(listing, lan_address=LAN, endpoint_port=4000),
                         {"listen": f"{LAN}:4000"})

    def test_a_wildcard_listener_is_refused(self):
        with self.assertRaises(ValueError):
            ls.check_native_listener("LISTEN 0 4096 0.0.0.0:4000 0.0.0.0:*\n", lan_address=LAN, endpoint_port=4000)

    def test_a_loopback_listener_is_refused(self):
        with self.assertRaises(ValueError):
            ls.check_native_listener("LISTEN 0 4096 127.0.0.1:4000 0.0.0.0:*\n", lan_address=LAN, endpoint_port=4000)


class RenderOnSutTests(unittest.TestCase):
    """Runs the SUT render script against a fake `docker` that returns the base model, then the merged model."""

    def render(self, effective):
        tmp = Path(tempfile.mkdtemp(prefix="lbm-start-"))
        fake = tmp / "bin"
        fake.mkdir()
        docker = fake / "docker"
        docker.write_text(FAKE_DOCKER, encoding="utf-8")
        docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
        base_file, effective_file = tmp / "base.json", tmp / "effective.json"
        base_file.write_text(json.dumps(BASE_MODEL), encoding="utf-8")
        effective_file.write_text(json.dumps(effective), encoding="utf-8")
        spec = spec_for(tmp)
        env = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}",
                   FAKE_BASE=str(base_file), FAKE_EFFECTIVE=str(effective_file))
        argv = ls.render_argv(spec, LAN, PORT)
        argv[0] = sys.executable
        done = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=60, check=True)
        return tmp, spec, json.loads(done.stdout)

    def test_override_is_written_owner_only_and_reports_facts_that_pass_the_check(self):
        tmp, spec, summary = self.render(EFFECTIVE_MODEL)
        override = Path(spec["lan_override"]["path"])
        self.assertEqual(stat.S_IMODE(override.stat().st_mode), 0o600)
        text = override.read_text(encoding="utf-8")
        self.assertIn(f'cgroup_parent: "{SLICE}"', text)
        self.assertIn(f'"{LAN}:18090:8080"', text)
        self.assertNotIn("127.0.0.1", text)
        self.assertEqual(ls.check_effective(summary, lan_address=LAN, endpoint_port=PORT, expected_services=2)[
            "endpoint_bindings"], 1)

    def test_a_merged_model_that_still_binds_loopback_is_refused_before_start(self):
        loopback = json.loads(json.dumps(EFFECTIVE_MODEL))
        loopback["services"]["app"]["ports"][0]["host_ip"] = "127.0.0.1"
        _, _, summary = self.render(loopback)
        with self.assertRaisesRegex(ValueError, "outside the LAN address"):
            ls.check_effective(summary, lan_address=LAN, endpoint_port=PORT, expected_services=2)

    def test_summary_carries_no_environment_values(self):
        _, _, summary = self.render(EFFECTIVE_MODEL)
        self.assertEqual(set(summary), {"override_sha256", "services"})
        self.assertEqual(set(summary["services"]["app"]), {"cgroup_parent", "ports"})


if __name__ == "__main__":
    unittest.main()
