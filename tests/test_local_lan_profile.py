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
