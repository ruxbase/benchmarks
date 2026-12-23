#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN host probes: Mac Generator and Linux SUT evidence.

Command runners are injected. The Mac runner executes local read-only commands;
the SUT runner executes one read-only command over the existing SSH multiplexed
connection. The SUT command never changes host state: no firewall, service,
process or container action is included.
"""

import hashlib
import json
import re

import local_lan_admission as la
from local_lan_profile import private_lan_address

# Ruxbase and Supabase use 12-hex project names; Appwrite uses the lowercase form. Both are shell-safe.
PROJECT_RE = re.compile(r"rbbench-(?:[a-f0-9]{12}|[a-z0-9][a-z0-9-]{2,24})")
MAX_PID = 4194304
REQUIRED_CONTROLLERS = {"cpu", "memory", "cpuset"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _digest(payload, nonce):
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((nonce + ":" + text).encode()).hexdigest()


def mac_sample(run):
    """One headroom sample: CPU, memory, memory pressure and swap on the Mac."""
    return {
        "cpu": la.parse_top_cpu(run(["top", "-l", "2", "-s", "1", "-n", "0"])),
        "memory": la.parse_vm_stat(run(["vm_stat"])),
        "memory_pressure_free_pct": la.parse_memory_pressure(run(["memory_pressure"])),
        "swap_used_mb": la.parse_swapusage(run(["sysctl", "-n", "vm.swapusage"])),
    }


def mac_admission(run, *, sut, mac, interface, nonce):
    """Admit the Mac only as a macOS Generator: direct route, expected interface and address."""
    sut_address = private_lan_address(sut)
    mac_address = private_lan_address(mac)
    route = la.parse_macos_route(run(["route", "-n", "get", sut_address]), interface)
    _require(route["destination"] == sut_address, "route destination differs from the SUT address")
    _require(run(["ipconfig", "getifaddr", interface]).strip() == mac_address,
             "generator address differs from the expected interface address")
    sample = mac_sample(run)
    return la.mac_receipt(route=route, cpu=sample["cpu"], memory=sample["memory"],
                          pressure_free_pct=sample["memory_pressure_free_pct"],
                          swap_used_mb=sample["swap_used_mb"], nonce=nonce)


def sut_probe_command(project):
    """Read-only SUT probe for one tagged sample. The project name is validated before use."""
    _require(PROJECT_RE.fullmatch(project) is not None, "invalid benchmark project name")
    return (
        "t=$(date +%s%3N); echo \"T $t\"; "
        "head -1 /proc/stat | sed 's/^/S /'; "
        "grep -E '^(MemAvailable|SwapTotal|SwapFree):' /proc/meminfo | awk '{print \"M\", $1, $2}' | tr -d ':'; "
        f"ids=$(docker ps -q --no-trunc --filter label=com.docker.compose.project={project}); "
        "[ -n \"$ids\" ] && docker inspect -f '{{.Name}} {{.State.Pid}}' $ids | while read name pid; do "
        "rel=$(awk -F: '$1==0{print $3}' /proc/$pid/cgroup); d=/sys/fs/cgroup$rel; "
        "t=$(date +%s%3N); u=$(awk '/^usage_usec /{print $2}' $d/cpu.stat); m=$(cat $d/memory.current); "
        "echo \"C ${name#/} $u $m $t\"; done"
    )


def native_process_probe_command(pid):
    """Read-only SUT probe for one native process: CPU ticks, VmRSS and VmSwap, plus host memory and CPU."""
    _require(isinstance(pid, int) and not isinstance(pid, bool) and 1 < pid < MAX_PID, "invalid native process id")
    return (
        "t=$(date +%s%3N); echo \"T $t\"; "
        "head -1 /proc/stat | sed 's/^/S /'; "
        "grep -E '^(MemAvailable|SwapTotal|SwapFree):' /proc/meminfo | awk '{print \"M\", $1, $2}' | tr -d ':'; "
        f"[ -r /proc/{pid}/stat ] && awk '{{print \"P\", $14+$15}}' /proc/{pid}/stat; "
        f"[ -r /proc/{pid}/status ] && awk '/^VmRSS:/{{r=$2}} /^VmSwap:/{{s=$2}} END{{print \"N\", r+0, s+0}}' /proc/{pid}/status"
    )


def sut_admission(*, route_text, meminfo_text, listen_text, controllers_text, ufw_text, sut, mac, device,
                  approved_ports, nonce):
    """Linux SUT evidence: route, host swap, cgroup controllers, listeners and UFW state."""
    sut_address = private_lan_address(sut)
    mac_address = private_lan_address(mac)
    route = la.parse_linux_route(route_text, sut_address, mac_address, device)
    meminfo = la.parse_meminfo(meminfo_text)
    swap_in_use = meminfo["swap_total_bytes"] - meminfo["swap_free_bytes"]
    _require(swap_in_use == 0, "host swap in use at admission")
    controllers = set(controllers_text.split())
    _require(REQUIRED_CONTROLLERS <= controllers, "required cgroup v2 controllers missing")
    la.check_ufw(ufw_text)
    la.check_listeners(la.parse_ss_listeners(listen_text), approved_ports, sut_address)
    observations = {
        "route": route,
        "mem_total_bytes": meminfo["mem_total_bytes"],
        "host_swap_total_bytes": meminfo["swap_total_bytes"],
        "controllers": sorted(controllers),
        "ufw_enabled": True,
        "approved_ports": sorted(approved_ports),
    }
    return {
        "kind": "LINUX_SUT_OBSERVATION",
        "status": "OBSERVED_REVIEW_REQUIRED",
        "ranked_ready": False,
        "os": "Linux",
        "host_swap_in_use_bytes": swap_in_use,
        "observations": observations,
        "fingerprint": _digest(observations, nonce),
    }


def sut_sample(run_remote, project=None, pid=None):
    """One SUT resource sample for a compose project or one native process, via the sampler's parser."""
    from local_lan_sampler import parse_sut_probe

    _require((project is None) != (pid is None), "exactly one of project or pid is required")
    command = native_process_probe_command(pid) if pid is not None else sut_probe_command(project)
    return parse_sut_probe(run_remote(command))
