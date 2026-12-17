"""LOCAL_BARE_METAL_LAN trial runner: origin rules, containment gate, publish gate and trial count."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import local_lan_campaign as camp
import local_lan_trials as lt

LAN_IP = "10.99.0.20"
APPROVED = [18090, 18080, 4000]


class LanOriginTests(unittest.TestCase):
    def test_origin_uses_the_private_lan_address_and_the_port(self):
        self.assertEqual(lt.lan_origin(LAN_IP, 18090), "http://10.99.0.20:18090")

    def test_origin_refuses_loopback_public_and_non_ipv4_addresses(self):
        for bad in ("127.0.0.1", "8.8.8.8", "not-an-ip", "::1"):
            with self.subTest(address=bad), self.assertRaises(ValueError):
                lt.lan_origin(bad, 18090)


class LanWorkloadTests(unittest.TestCase):
    MANIFEST = {"tenants": 100}

    def test_workload_targets_the_lan_origin_and_is_labelled_lan(self):
        with mock.patch.object(lt.rb, "plan", return_value={"platform": "ruxbase", "origin": "x"}) as plan, \
                mock.patch.object(lt.rb, "extend_plan", side_effect=lambda w, mode, *a: {**w, "mode": mode}):
            workload = lt.build_lan_workload("ruxbase", LAN_IP, 18090, self.MANIFEST, "read", 100, 10,
                                             approved_ports=APPROVED)
        self.assertEqual(workload["origin"], "http://10.99.0.20:18090")
        self.assertEqual(workload["origin_kind"], "LAN")
        self.assertEqual(workload["mode"], "read")
        self.assertTrue(plan.called)

    def test_workload_refuses_a_port_that_is_not_approved(self):
        with self.assertRaises(ValueError):
            lt.build_lan_workload("ruxbase", LAN_IP, 5432, self.MANIFEST, "read", 100, 10, approved_ports=APPROVED)


class HarnessRowTests(unittest.TestCase):
    def test_auth_and_realtime_rows_are_never_run(self):
        called = []
        runner = lt.make_trial_runner(self._config(), stamp="t", run_trial=lambda row, **kw: called.append(row))
        for mode in ("auth", "realtime"):
            with self.subTest(mode=mode):
                self.assertEqual(runner({"platform": "ruxbase", "mode": mode, "rate": 100, "seconds": 10,
                                         "warm_up_seconds": 10}), camp.HARNESS_PENDING)
        self.assertEqual(called, [])

    @staticmethod
    def _config():
        return {"lan_ip": LAN_IP, "approved_ports": APPROVED, "control_path": "/tmp/cm", "ssh_target": "sut",
                "dataset": "/tmp/fixture", "out_root": "/tmp/out", "platforms": {}}


class EligibleCountTests(unittest.TestCase):
    def test_eleven_planned_rows_are_eligible_lan_trials(self):
        eligible = [row for row in camp.MATRIX
                    if row["status"] == "PLANNED" and row["mode"] not in lt.HARNESS_MODES]
        self.assertEqual(len(eligible), 11)
        self.assertEqual(sorted({row["platform"] for row in eligible}),
                         ["appwrite", "ruxbase", "supabase", "trailbase"])
        self.assertEqual(sum(row["mode"] == "read" for row in eligible), 4)


class ContainmentTests(unittest.TestCase):
    def test_closed_approved_port_and_open_database_port_are_reported(self):
        open_ports = {(LAN_IP, 18090), (LAN_IP, 5432)}
        problems = lt.containment_problems(LAN_IP, APPROVED, connect=lambda h, p: (h, p) in open_ports)
        self.assertIn("approved port 18080 not reachable", problems)
        self.assertIn("forbidden port 5432 reachable", problems)
        self.assertNotIn("approved port 18090 not reachable", problems)

    def test_all_approved_ports_open_and_no_database_port_is_clean(self):
        open_ports = {(LAN_IP, p) for p in APPROVED}
        self.assertEqual(lt.containment_problems(LAN_IP, APPROVED, connect=lambda h, p: (h, p) in open_ports), [])


class PublishGateTests(unittest.TestCase):
    def test_campaign_refuses_without_explicit_publish_confirmation(self):
        with self.assertRaises(ValueError):
            lt.run_campaign({}, stamp="t", confirm_lan_publish=False)

    def test_campaign_refuses_when_containment_fails(self):
        config = {"lan_ip": LAN_IP, "approved_ports": APPROVED}
        with self.assertRaises(ValueError) as caught:
            lt.run_campaign(config, stamp="t", confirm_lan_publish=True,
                            containment=lambda ip, ports: ["approved port 18090 not reachable"],
                            runner=lambda row: self.fail("no trial may run after a containment failure"))
        self.assertIn("containment failed", str(caught.exception))


class ConfigTests(unittest.TestCase):
    def test_config_with_a_public_lan_address_is_refused(self):
        self._assert_config_refused({"lan_ip": "8.8.8.8"})

    def test_config_with_a_privileged_or_non_integer_port_is_refused(self):
        self._assert_config_refused({"approved_ports": [80]})
        self._assert_config_refused({"approved_ports": ["18090"]})

    def test_config_missing_a_required_key_is_refused(self):
        full = {"lan_ip": LAN_IP, "approved_ports": APPROVED, "control_path": "/c", "ssh_target": "s",
                "dataset": "/d", "out_root": "/o", "platforms": {}}
        for key in lt.REQUIRED_CONFIG_KEYS:
            with self.subTest(missing=key):
                partial = {k: v for k, v in full.items() if k != key}
                self._assert_config_refused(partial, base=partial)

    def test_valid_config_loads_and_keeps_its_platforms(self):
        platforms = {name: {"users_file": "/home/az/u.json"} for name in ("ruxbase", "supabase", "appwrite", "trailbase")}
        config = {"lan_ip": LAN_IP, "approved_ports": APPROVED, "control_path": "/c", "ssh_target": "s",
                  "dataset": "/d", "out_root": "/o", "platforms": platforms}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            loaded = lt.load_config(path)
        self.assertEqual(sorted(loaded["platforms"]), ["appwrite", "ruxbase", "supabase", "trailbase"])

    def test_config_missing_one_of_the_four_platforms_is_refused(self):
        platforms = {name: {"users_file": "/u"} for name in ("ruxbase", "supabase", "appwrite")}
        self._assert_config_refused({"platforms": platforms})

    def _assert_config_refused(self, overrides, base=None):
        base = base or {"lan_ip": LAN_IP, "approved_ports": APPROVED, "control_path": "/c", "ssh_target": "s",
                        "dataset": "/d", "out_root": "/o", "platforms": {}}
        config = {**base, **overrides}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            with self.assertRaises(ValueError):
                lt.load_config(path)


if __name__ == "__main__":
    unittest.main()
