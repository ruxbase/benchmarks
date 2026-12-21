import os
import unittest
from unittest import mock

import lan_diagnostic_authorization as lan
import read_bench

IDENTITY = {"authorization_marker": "m", "machine_id": "0" * 32,
            "lan_bind": "192.0.2.61", "lan_port": 18090}


class LanOriginTest(unittest.TestCase):
    def test_accepts_the_pinned_lan_origin(self):
        self.assertEqual(lan.check_lan_origin("http://192.0.2.61:18090", IDENTITY),
                         "http://192.0.2.61:18090")

    def test_refuses_another_address(self):
        with self.assertRaisesRegex(ValueError, "pinned LAN bind"):
            lan.check_lan_origin("http://192.0.2.62:18090", IDENTITY)

    def test_refuses_another_port(self):
        with self.assertRaisesRegex(ValueError, "pinned LAN bind"):
            lan.check_lan_origin("http://192.0.2.61:18091", IDENTITY)

    def test_refuses_https(self):
        with self.assertRaisesRegex(ValueError, "bare literal HTTP"):
            lan.check_lan_origin("https://192.0.2.61:18090", IDENTITY)

    def test_refuses_a_path_or_credentials(self):
        for origin in ("http://192.0.2.61:18090/api", "http://u:p@192.0.2.61:18090"):
            with self.assertRaisesRegex(ValueError, "bare literal HTTP"):
                lan.check_lan_origin(origin, IDENTITY)


class TargetOriginModeTest(unittest.TestCase):
    def test_loopback_origin_still_required_without_the_lan_flag(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(read_bench.target_origin("http://127.0.0.1:18090"),
                             "http://127.0.0.1:18090")
            with self.assertRaisesRegex(ValueError, "loopback"):
                read_bench.target_origin("http://192.0.2.61:18090")

    def test_lan_flag_accepts_only_the_pinned_lan_origin(self):
        with mock.patch.dict(os.environ, {lan.ENV_FLAG: "m"}, clear=True), \
                mock.patch.object(lan, "load_identity", return_value=IDENTITY):
            self.assertEqual(read_bench.target_origin("http://192.0.2.61:18090"),
                             "http://192.0.2.61:18090")
            with self.assertRaisesRegex(ValueError, "pinned LAN bind"):
                read_bench.target_origin("http://127.0.0.1:18090")


class RateContractTest(unittest.TestCase):
    def test_owner_rates_are_in_the_closed_set(self):
        for rate in (100, 250, 500):
            self.assertIn(rate, read_bench.RATES)

    def test_arrival_schedule_accepts_the_owner_rates(self):
        import pathlib
        js = (pathlib.Path(__file__).resolve().parents[1] / "workloads" / "arrival-schedule.js").read_text()
        self.assertIn("250", js.split("includes(rate)")[0])


if __name__ == "__main__":
    unittest.main()
