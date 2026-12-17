"""TDD for LOCAL_BARE_METAL_LAN admission: macOS Generator and Linux SUT observations.

Canned command output is used for parsing. No Linux receipt is ever produced for
the macOS Generator; the Mac observation kind is its own and is never pooled with
the official Linux admission receipts.
"""

import json
import unittest

import local_lan_admission as la

MAC = "10.99.0.76"
SUT = "10.99.0.61"
IFACE = "ifmac0"

ROUTE_MAC = """   route to: 10.99.0.61
destination: 10.99.0.61
  interface: ifmac0
      flags: <UP,HOST,DONE,LLINFO,WASCLONED,IFSCOPE,IFREF>
"""

ROUTE_MAC_VIA_GATEWAY = ROUTE_MAC.replace("  interface: ifmac0", "    gateway: 192.168.1.1\n  interface: ifmac0")

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                9052.
Pages active:                            321323.
Pages inactive:                          314455.
Pages speculative:                        11226.
Pages wired down:                        220041.
Pages purgeable:                          11003.
Pages occupied by compressor:           1512303.
"""

TOP = """Processes: 512 total
CPU usage: 9.1% user, 14.0% sys, 76.8% idle
CPU usage: 8.33% user, 12.94% sys, 78.71% idle
"""

MEMPRESSURE = "The system has 25769803776 (1572864 pages with a page size of 16384).\nSystem-wide memory free percentage: 42%\n"

SWAP = "total = 2048.00M  used = 1024.50M  free = 1023.50M  (encrypted)\n"

MEMINFO = """MemTotal:       15766972 kB
MemFree:          746500 kB
MemAvailable:   14672364 kB
SwapTotal:       4194300 kB
SwapFree:        4194300 kB
"""

LINUX_ROUTE = (
    '[{"dst":"10.99.0.76","dev":"ifsut0","prefsrc":"10.99.0.61",'
    '"uid":1000,"cache":[],"flags":[]}]'
)

SS_OK = """State  Recv-Q Send-Q Local Address:Port Peer Address:PortProcess
LISTEN 0      4096   0.0.0.0:22         0.0.0.0:*
LISTEN 0      128    *:5201             *:*
LISTEN 0      4096   127.0.0.1:43187    0.0.0.0:*
LISTEN 0      4096   10.99.0.61:18090 0.0.0.0:*
LISTEN 0      4096   [::]:22            [::]:*
"""

SS_WILDCARD_APP = SS_OK.replace("10.99.0.61:18090", "0.0.0.0:18090")


class MacRouteTests(unittest.TestCase):
    def test_direct_route_on_expected_interface_is_accepted(self):
        row = la.parse_macos_route(ROUTE_MAC, IFACE)
        self.assertEqual(row, {"destination": SUT, "interface": IFACE})

    def test_wrong_interface_is_refused(self):
        with self.assertRaises(ValueError):
            la.parse_macos_route(ROUTE_MAC, "en0")

    def test_route_through_gateway_is_refused(self):
        with self.assertRaises(ValueError):
            la.parse_macos_route(ROUTE_MAC_VIA_GATEWAY, IFACE)

    def test_missing_interface_line_is_refused(self):
        with self.assertRaises(ValueError):
            la.parse_macos_route("destination: 10.99.0.61\n", IFACE)


class MacHeadroomTests(unittest.TestCase):
    def test_cpu_uses_the_last_sample(self):
        cpu = la.parse_top_cpu(TOP)
        self.assertEqual(cpu, {"user_pct": 8.33, "sys_pct": 12.94, "idle_pct": 78.71})

    def test_missing_cpu_sample_is_refused(self):
        with self.assertRaises(ValueError):
            la.parse_top_cpu("Processes: 512 total\n")

    def test_vm_stat_counts_bytes_from_page_size(self):
        mem = la.parse_vm_stat(VM_STAT)
        self.assertEqual(mem["page_size"], 16384)
        self.assertEqual(mem["compressor_bytes"], 1512303 * 16384)
        self.assertEqual(mem["free_bytes"], 9052 * 16384)

    def test_memory_pressure_free_percentage(self):
        self.assertEqual(la.parse_memory_pressure(MEMPRESSURE), 42)

    def test_swap_usage_in_mebibytes(self):
        self.assertEqual(la.parse_swapusage(SWAP), 1024.5)


class SutObservationTests(unittest.TestCase):
    def test_meminfo_values_are_bytes(self):
        mem = la.parse_meminfo(MEMINFO)
        self.assertEqual(mem["mem_total_bytes"], 15766972 * 1024)
        self.assertEqual(mem["swap_total_bytes"], 4194300 * 1024)
        self.assertEqual(mem["swap_free_bytes"], 4194300 * 1024)

    def test_linux_route_reuses_the_existing_validator(self):
        row = la.parse_linux_route(LINUX_ROUTE, SUT, MAC, "ifsut0")
        self.assertEqual(row["dev"], "ifsut0")

    def test_linux_route_on_wrong_device_is_refused(self):
        with self.assertRaises(ValueError):
            la.parse_linux_route(LINUX_ROUTE, SUT, MAC, "eth9")

    def test_listeners_allow_ssh_existing_iperf3_and_loopback_only(self):
        found = la.parse_ss_listeners(SS_OK)
        la.check_listeners(found, approved_ports={18090}, lan_address=SUT)

    def test_wildcard_benchmark_port_is_refused(self):
        found = la.parse_ss_listeners(SS_WILDCARD_APP)
        with self.assertRaises(ValueError):
            la.check_listeners(found, approved_ports={18090}, lan_address=SUT)

    def test_unexpected_wildcard_listener_is_refused(self):
        extra = SS_OK + "LISTEN 0 4096 0.0.0.0:2375 0.0.0.0:*\n"
        with self.assertRaises(ValueError):
            la.check_listeners(la.parse_ss_listeners(extra), approved_ports={18090}, lan_address=SUT)

    def test_docker_tcp_socket_is_refused(self):
        extra = SS_OK + "LISTEN 0 4096 10.99.0.61:2376 0.0.0.0:*\n"
        with self.assertRaises(ValueError):
            la.check_listeners(la.parse_ss_listeners(extra), approved_ports={18090}, lan_address=SUT)

    def test_ufw_must_be_enabled(self):
        la.check_ufw("ENABLED=yes\n")
        with self.assertRaises(ValueError):
            la.check_ufw("ENABLED=no\n")


class OriginTests(unittest.TestCase):
    def test_canonical_lan_origin_is_admitted(self):
        self.assertEqual(
            la.admit_origin(f"http://{SUT}:18090", SUT, {18090}),
            {"origin": f"http://{SUT}:18090", "port": 18090, "address": SUT},
        )

    def test_refuses_other_hosts_ports_schemes_and_paths(self):
        bad = [
            f"http://10.99.0.62:18090",
            f"http://{SUT}:18091",
            f"https://{SUT}:18090",
            f"http://{SUT}:18090/api",
            f"http://{SUT}:18090?x=1",
            f"http://user@{SUT}:18090",
            f"http://localhost:18090",
            f"http://{SUT}:018090",
        ]
        for origin in bad:
            with self.subTest(origin=origin):
                with self.assertRaises(ValueError):
                    la.admit_origin(origin, SUT, {18090})


class ReceiptTests(unittest.TestCase):
    def test_mac_observation_is_its_own_kind_with_no_linux_receipts(self):
        receipt = la.mac_receipt(
            route=la.parse_macos_route(ROUTE_MAC, IFACE),
            cpu=la.parse_top_cpu(TOP),
            memory=la.parse_vm_stat(VM_STAT),
            pressure_free_pct=la.parse_memory_pressure(MEMPRESSURE),
            swap_used_mb=la.parse_swapusage(SWAP),
            nonce="a" * 32,
        )
        self.assertEqual(receipt["kind"], "MACOS_GENERATOR_OBSERVATION")
        self.assertEqual(receipt["ranked_ready"], False)
        self.assertNotIn("host_receipt_sha256", receipt)
        self.assertEqual(len(receipt["fingerprint"]), 64)

    def test_fingerprint_changes_when_observations_change(self):
        base = dict(route=la.parse_macos_route(ROUTE_MAC, IFACE), cpu=la.parse_top_cpu(TOP),
                    memory=la.parse_vm_stat(VM_STAT), pressure_free_pct=42, swap_used_mb=1024.5, nonce="a" * 32)
        changed = dict(base, pressure_free_pct=10)
        self.assertNotEqual(la.mac_receipt(**base)["fingerprint"], la.mac_receipt(**changed)["fingerprint"])

    def test_receipt_is_json_serialisable(self):
        receipt = la.mac_receipt(route={"destination": SUT, "interface": IFACE}, cpu={"user_pct": 1, "sys_pct": 1, "idle_pct": 98},
                                 memory={"page_size": 16384, "free_bytes": 1, "compressor_bytes": 2},
                                 pressure_free_pct=40, swap_used_mb=0.0, nonce="b" * 32)
        json.dumps(receipt, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
