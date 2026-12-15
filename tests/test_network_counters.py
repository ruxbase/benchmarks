import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import network_counters as n

DEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 111 1 0 0 0 0 0 0 222 2 0 0 0 0 0 0
  eth1: 5000 10 0 0 0 0 0 0 7000 12 0 0 0 0 0 0
"""
SNMP = """Ip: Forwarding
Tcp: RtoAlgorithm RtoMin RetransSegs OutRsts
Tcp: 1 200 42 3
"""


def args(**over):
    base = dict(trial_id="a" * 32, host="sut", interface="eth1", private_ip="10.0.0.1",
                peer="10.0.0.2", clock_offset_ms=0, seconds=75)
    base.update(over)
    return SimpleNamespace(**base)


class NetworkCounterTests(unittest.TestCase):
    def test_rows_use_actual_counter_formats_and_generator_clock(self):
        got = n.row("a" * 32, "sut", "eth1", "10.0.0.1", 250, 1_700_000_000_250, DEV, SNMP)
        self.assertEqual(got, {"timestamp_ms": 1_700_000_000_000, "trial_id": "a" * 32, "host": "sut",
                               "interface": "eth1", "private_ip": "10.0.0.1", "rx_bytes": 5000,
                               "tx_bytes": 7000, "retransmits": 42})
        for bad in (lambda: n.interface_bytes(DEV, "eth9"), lambda: n.tcp_retransmits("Tcp: x\n")):
            with self.assertRaises(ValueError):
                bad()

    def test_scope_is_private_route_bound_and_bounded(self):
        route = json.dumps([{"dst": "10.0.0.2", "dev": "eth1", "prefsrc": "10.0.0.1"}])
        with patch.object(n.h, "command", return_value=route):
            self.assertEqual(n.check_scope(args()), "10.0.0.1")
            for over in (dict(interface="lo"), dict(interface="eth2"), dict(private_ip="8.8.8.8"),
                         dict(trial_id="x"), dict(host="other"), dict(seconds=5), dict(seconds=999),
                         dict(host="generator", clock_offset_ms=5), dict(clock_offset_ms=1001)):
                with self.subTest(over=over), self.assertRaises(ValueError):
                    n.check_scope(args(**over))

    def test_refuses_without_linux_and_inside_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            argv = ["--trial-id", "a" * 32, "--host", "sut", "--interface", "eth1", "--private-ip",
                    "10.0.0.1", "--peer", "10.0.0.2", "--out", str(Path(d) / "net.jsonl")]
            with patch.object(n.sys, "platform", "darwin"):
                self.assertEqual(n.main(argv), 2)
            self.assertFalse((Path(d) / "net.jsonl").exists())
        with patch.object(n.sys, "platform", "linux"):
            self.assertEqual(n.main(argv[:-1] + [str(Path(n.__file__).parent / "net.jsonl")]), 2)
