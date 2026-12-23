"""TDD for the LOCAL_BARE_METAL_LAN compose transforms (zero swap, private LAN publish).

The official deployment model is never changed: these transforms take a copy and
return a new model for the local profile only.
"""

import copy
import unittest

import local_lan_profile as lp

GIB = 1024 ** 3
LAN = "10.99.0.61"


def model():
    return {
        "name": "rbbench-000000000000",
        "services": {
            "postgres": {"cpus": 3, "mem_limit": 4 * GIB, "image": "db"},
            "app": {
                "cpus": 2,
                "mem_limit": 2 * GIB,
                "ports": [{"target": 8090, "published": "18090", "host_ip": "127.0.0.1", "protocol": "tcp"}],
            },
        },
    }


class ZeroSwapTests(unittest.TestCase):
    def test_every_service_gets_memswap_equal_to_memory_limit(self):
        out = lp.zero_swap(model())
        self.assertEqual(out["services"]["postgres"]["memswap_limit"], 4 * GIB)
        self.assertEqual(out["services"]["app"]["memswap_limit"], 2 * GIB)

    def test_input_model_is_not_mutated(self):
        original = model()
        snapshot = copy.deepcopy(original)
        lp.zero_swap(original)
        self.assertEqual(original, snapshot)

    def test_service_without_memory_limit_is_refused(self):
        bad = model()
        del bad["services"]["app"]["mem_limit"]
        with self.assertRaises(ValueError):
            lp.zero_swap(bad)

    def test_non_integer_memory_limit_is_refused(self):
        bad = model()
        bad["services"]["app"]["mem_limit"] = "2g"
        with self.assertRaises(ValueError):
            lp.zero_swap(bad)


class LanAddressTests(unittest.TestCase):
    def test_accepts_rfc1918_literal(self):
        self.assertEqual(lp.private_lan_address(LAN), LAN)

    def test_refuses_loopback_public_wildcard_and_names(self):
        for value in ("127.0.0.1", "8.8.8.8", "0.0.0.0", "sut.local", "::1", "10.99.0.61/24"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    lp.private_lan_address(value)


class LanPublishTests(unittest.TestCase):
    def test_publishes_only_the_approved_port_on_the_lan_address(self):
        out = lp.publish_on_lan(model(), LAN, {18090})
        self.assertEqual(out["services"]["app"]["ports"][0]["host_ip"], LAN)
        self.assertEqual(out["services"]["app"]["ports"][0]["published"], "18090")
        self.assertNotIn("ports", out["services"]["postgres"])

    def test_unapproved_published_port_is_refused(self):
        bad = model()
        bad["services"]["app"]["ports"][0]["published"] = "19999"
        with self.assertRaises(ValueError):
            lp.publish_on_lan(bad, LAN, {18090})

    def test_no_matching_port_fails_closed(self):
        with self.assertRaises(ValueError):
            lp.publish_on_lan(model(), LAN, {18080})

    def test_already_lan_bound_port_is_refused(self):
        bad = model()
        bad["services"]["app"]["ports"][0]["host_ip"] = "0.0.0.0"
        with self.assertRaises(ValueError):
            lp.publish_on_lan(bad, LAN, {18090})

    def test_input_model_is_not_mutated(self):
        original = model()
        snapshot = copy.deepcopy(original)
        lp.publish_on_lan(original, LAN, {18090})
        self.assertEqual(original, snapshot)


class EnvelopeTests(unittest.TestCase):
    def test_official_loopback_model_fits_the_common_envelope(self):
        lp.check_envelope(model())

    def test_over_budget_model_is_refused(self):
        bad = model()
        bad["services"]["extra"] = {"cpus": 1, "mem_limit": GIB}
        with self.assertRaises(ValueError):
            lp.check_envelope(bad)


if __name__ == "__main__":
    unittest.main()


try:
    import yaml
except ImportError:  # the override check is skipped where PyYAML is unavailable
    yaml = None


def _override_loader():
    class OverrideLoader(yaml.SafeLoader):
        pass

    def tagged(loader, suffix, node):
        return loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_scalar(node)

    OverrideLoader.add_multi_constructor("!", tagged)
    return OverrideLoader


def two_publishing_services():
    return {
        "name": "rbbench-000000000000",
        "services": {
            "postgres": {"cpus": 1, "mem_limit": GIB, "image": "db"},
            "traefik": {
                "cpus": 0.5, "mem_limit": GIB, "image": "gateway",
                "ports": [
                    {"target": 80, "published": "18080", "host_ip": "127.0.0.1", "protocol": "tcp"},
                    {"target": 8084, "published": "18084", "host_ip": "127.0.0.1", "protocol": "tcp"},
                ],
            },
            "admin": {
                "cpus": 0.5, "mem_limit": GIB, "image": "admin",
                "ports": [{"target": 9000, "published": "19000", "host_ip": "127.0.0.1", "protocol": "tcp"}],
            },
        },
    }


class SlicePlacementTests(unittest.TestCase):
    def test_every_service_joins_the_shared_parent_slice(self):
        out = lp.place_in_slice(model())
        for name, service in out["services"].items():
            with self.subTest(service=name):
                self.assertEqual(service["cgroup_parent"], "rbbenchbudget.slice")

    def test_input_model_is_not_mutated(self):
        original = model()
        before = copy.deepcopy(original)
        lp.place_in_slice(original)
        self.assertEqual(original, before)

    def test_only_the_owner_slice_name_is_accepted(self):
        with self.assertRaises(ValueError):
            lp.place_in_slice(model(), "system.slice")


class KeepOnlyApprovedPortsTests(unittest.TestCase):
    def test_non_approved_loopback_bindings_are_removed_explicitly(self):
        out = lp.keep_only_approved_ports(two_publishing_services(), {18080})
        self.assertEqual([b["published"] for b in out["services"]["traefik"]["ports"]], ["18080"])
        self.assertEqual(out["services"]["admin"]["ports"], [])
        self.assertNotIn("ports", out["services"]["postgres"])

    def test_input_model_is_not_mutated(self):
        original = two_publishing_services()
        before = copy.deepcopy(original)
        lp.keep_only_approved_ports(original, {18080})
        self.assertEqual(original, before)


class LanOverrideTests(unittest.TestCase):
    def test_override_publishes_only_the_approved_port_on_the_lan_address(self):
        text = lp.lan_override_text(two_publishing_services(), LAN, {18080})
        self.assertIn(f'"{LAN}:18080:80"', text)
        self.assertNotIn("18084", text)
        self.assertNotIn("19000", text)
        self.assertNotIn("127.0.0.1", text)

    def test_override_clears_loopback_bindings_that_are_not_approved(self):
        text = lp.lan_override_text(two_publishing_services(), LAN, {18080})
        self.assertIn('"admin":', text)
        self.assertIn("ports: !override []", text)

    def test_every_service_is_placed_in_the_slice(self):
        text = lp.lan_override_text(two_publishing_services(), LAN, {18080})
        self.assertEqual(text.count('cgroup_parent: "rbbenchbudget.slice"'), 3)

    def test_override_refuses_a_wildcard_or_public_lan_address(self):
        for bad in ("0.0.0.0", "8.8.8.8", "127.0.0.1"):
            with self.subTest(address=bad), self.assertRaises(ValueError):
                lp.lan_override_text(two_publishing_services(), bad, {18080})

    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_override_is_valid_yaml_with_the_compose_override_tag(self):
        text = lp.lan_override_text(two_publishing_services(), LAN, {18080})
        parsed = yaml.load(text, Loader=_override_loader())
        self.assertEqual(parsed["services"]["traefik"]["ports"], [f"{LAN}:18080:80"])
        self.assertEqual(parsed["services"]["admin"]["ports"], [])
