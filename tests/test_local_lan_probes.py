"""TDD for the LOCAL_BARE_METAL_LAN host probes: admission evidence and sample collection.

Command runners are injected, so these tests run without either host. The real
runners are used only by the rehearsal and measured execution entry points.
"""

import unittest

import local_lan_probes as pr

SUT = "10.99.0.61"
MAC = "10.99.0.76"
IFACE = "ifmac0"
SUT_IFACE = "ifsut0"

ROUTE_MAC = "   route to: 10.99.0.61\ndestination: 10.99.0.61\n  interface: ifmac0\n"
IFADDR = "10.99.0.76\n"
TOP = "CPU usage: 8.33% user, 12.94% sys, 78.71% idle\n"
VMSTAT = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
          "Pages free: 9052.\nPages occupied by compressor: 1512303.\n")
PRESSURE = "System-wide memory free percentage: 42%\n"
SWAP = "total = 2048.00M  used = 1024.50M  free = 1023.50M  (encrypted)\n"
ROUTE_SUT = '[{"dst":"10.99.0.76","dev":"ifsut0","prefsrc":"10.99.0.61"}]'
MEMINFO = ("MemTotal: 15766972 kB\nMemAvailable: 14672364 kB\nSwapTotal: 4194300 kB\nSwapFree: 4194300 kB\n")
LISTEN = ("State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
          "LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*\nLISTEN 0 128 *:5201 *:*\n"
          "LISTEN 0 4096 10.99.0.61:18090 0.0.0.0:*\n")
CONTROLLERS = "cpuset cpu io memory hugetlb pids rdma misc dmem\n"
UFW = "ENABLED=yes\n"


def fake_mac(outputs):
    def run(argv):
        key = " ".join(argv)
        if key not in outputs:
            raise OSError(f"unexpected command {key}")
        return outputs[key]
    return run


MAC_OUTPUTS = {
    f"route -n get {SUT}": ROUTE_MAC,
    f"ipconfig getifaddr {IFACE}": IFADDR,
    "top -l 2 -s 1 -n 0": TOP,
    "vm_stat": VMSTAT,
    "memory_pressure": PRESSURE,
    "sysctl -n vm.swapusage": SWAP,
}


class MacProbeTests(unittest.TestCase):
    def test_admission_checks_route_and_generator_address_then_returns_observation(self):
        receipt = pr.mac_admission(fake_mac(MAC_OUTPUTS), sut=SUT, mac=MAC, interface=IFACE, nonce="c" * 32)
        self.assertEqual(receipt["kind"], "MACOS_GENERATOR_OBSERVATION")
        self.assertEqual(receipt["observations"]["route"]["interface"], IFACE)

    def test_generator_address_must_match_the_interface(self):
        outputs = dict(MAC_OUTPUTS, **{f"ipconfig getifaddr {IFACE}": "10.99.0.99\n"})
        with self.assertRaises(ValueError):
            pr.mac_admission(fake_mac(outputs), sut=SUT, mac=MAC, interface=IFACE, nonce="c" * 32)

    def test_a_missing_probe_command_fails_closed(self):
        outputs = dict(MAC_OUTPUTS)
        del outputs["vm_stat"]
        with self.assertRaises(OSError):
            pr.mac_admission(fake_mac(outputs), sut=SUT, mac=MAC, interface=IFACE, nonce="c" * 32)

    def test_mac_sample_returns_headroom_only(self):
        sample = pr.mac_sample(fake_mac(MAC_OUTPUTS))
        self.assertEqual(sample["cpu"]["idle_pct"], 78.71)
        self.assertEqual(sample["memory_pressure_free_pct"], 42)
        self.assertEqual(sample["swap_used_mb"], 1024.5)


class SutProbeTests(unittest.TestCase):
    def test_remote_probe_command_contains_only_read_only_commands(self):
        cmd = pr.sut_probe_command("rbbench-375d5470ea20")
        for fragment in ("/proc/stat", "/proc/meminfo", "docker inspect", "/proc/$pid/cgroup", "cpu.stat",
                         "memory.current", "rbbench-375d5470ea20"):
            self.assertIn(fragment, cmd)
        for forbidden in ("rm ", "kill", "systemctl", "iptables", "ufw ", "docker stats"):
            self.assertNotIn(forbidden, cmd)

    def test_sut_admission_accepts_the_expected_route_listeners_and_ufw(self):
        receipt = pr.sut_admission(
            route_text=ROUTE_SUT, meminfo_text=MEMINFO, listen_text=LISTEN, controllers_text=CONTROLLERS,
            ufw_text=UFW, sut=SUT, mac=MAC, device=SUT_IFACE, approved_ports={18090}, nonce="d" * 32)
        self.assertEqual(receipt["kind"], "LINUX_SUT_OBSERVATION")
        self.assertEqual(receipt["ranked_ready"], False)
        self.assertEqual(receipt["host_swap_in_use_bytes"], 0)

    def test_sut_admission_refuses_host_swap_in_use(self):
        swapped = MEMINFO.replace("SwapFree: 4194300", "SwapFree: 1194300")
        with self.assertRaises(ValueError):
            pr.sut_admission(route_text=ROUTE_SUT, meminfo_text=swapped, listen_text=LISTEN, controllers_text=CONTROLLERS,
                             ufw_text=UFW, sut=SUT, mac=MAC, device=SUT_IFACE, approved_ports={18090}, nonce="d" * 32)

    def test_sut_admission_refuses_missing_cgroup_controllers(self):
        with self.assertRaises(ValueError):
            pr.sut_admission(route_text=ROUTE_SUT, meminfo_text=MEMINFO, listen_text=LISTEN, controllers_text="io\n",
                             ufw_text=UFW, sut=SUT, mac=MAC, device=SUT_IFACE, approved_ports={18090}, nonce="d" * 32)

    def test_sut_admission_refuses_wildcard_benchmark_port(self):
        bad = LISTEN.replace("10.99.0.61:18090", "0.0.0.0:18090")
        with self.assertRaises(ValueError):
            pr.sut_admission(route_text=ROUTE_SUT, meminfo_text=MEMINFO, listen_text=bad, controllers_text=CONTROLLERS,
                             ufw_text=UFW, sut=SUT, mac=MAC, device=SUT_IFACE, approved_ports={18090}, nonce="d" * 32)


class ProbeTimingTests(unittest.TestCase):
    def test_each_container_is_stamped_inside_the_loop_just_before_its_counter_reads(self):
        cmd = pr.sut_probe_command("rbbench-appwrite-lan3")
        loop = cmd.index("while read")
        stamp = cmd.index("t=$(date +%s%3N); u=$(awk", loop)
        self.assertLess(stamp, cmd.index("cpu.stat", stamp))
        self.assertIn("m=$(cat $d/memory.current)", cmd[stamp:])
        self.assertIn('echo "C ${name#/} $u $m $t"', cmd)


class AppwriteProjectProbeTests(unittest.TestCase):
    def test_sut_probe_accepts_the_appwrite_project_name(self):
        cmd = pr.sut_probe_command("rbbench-appwrite-lan3")
        self.assertIn("com.docker.compose.project=rbbench-appwrite-lan3", cmd)

    def test_sut_probe_still_accepts_the_twelve_hex_project_form(self):
        self.assertIn("rbbench-375d5470ea20", pr.sut_probe_command("rbbench-375d5470ea20"))

    def test_sut_probe_refuses_shell_metacharacters_in_the_project(self):
        for hostile in ("rbbench-appwrite;id", "rbbench-appwrite$(id)", "rbbench-Appwrite", "rbbench-x y"):
            with self.subTest(project=hostile), self.assertRaises(ValueError):
                pr.sut_probe_command(hostile)


class NativeProcessProbeTests(unittest.TestCase):
    def test_native_probe_reads_only_the_named_process_and_host_memory(self):
        import local_lan_probes as probes

        command = probes.native_process_probe_command(4242)
        self.assertIn("/proc/4242/stat", command)
        self.assertIn("/proc/4242/status", command)
        self.assertNotIn("docker", command)

    def test_native_probe_refuses_a_non_integer_process_id(self):
        import local_lan_probes as probes

        with self.assertRaises(ValueError):
            probes.native_process_probe_command("4242; rm -rf /")

    def test_sut_sample_needs_exactly_one_target(self):
        import local_lan_probes as probes

        with self.assertRaises(ValueError):
            probes.sut_sample(lambda command: "", None, None)


if __name__ == "__main__":
    unittest.main()
