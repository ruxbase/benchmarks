#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN admission: macOS Generator observations and SUT containment checks.

Parsing functions take command output as text, so they can be tested without
the host. The macOS Generator observation has its own kind and never carries a
Linux host receipt. Linux route validation reuses link_admission.validate_route
unchanged, so the official link contract is not modified.
"""

import hashlib
import json
import re
from urllib.parse import urlsplit

import link_admission as link
from local_lan_profile import private_lan_address

WILDCARD_ADDRESSES = {"0.0.0.0", "*", "::"}
ALLOWED_WILDCARD_PORTS = {22, 5201}  # SSH, and the pre-existing iperf3 service (left unchanged)
DOCKER_TCP_PORTS = {2375, 2376}
SSH_PORT = 22
MAC_OBSERVATION_KIND = "MACOS_GENERATOR_OBSERVATION"
_CPU_RE = re.compile(r"CPU usage: ([\d.]+)% user, ([\d.]+)% sys, ([\d.]+)% idle")
_PAGE_RE = re.compile(r"^Pages ([a-z ]+?):\s+(\d+)\.", re.MULTILINE)
_PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes")
_PRESSURE_RE = re.compile(r"System-wide memory free percentage: (\d+)%")
_SWAP_RE = re.compile(r"used = ([\d.]+)M")
_MEMINFO_RE = re.compile(r"^(\w+):\s+(\d+) kB$", re.MULTILINE)


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def parse_macos_route(text, expected_interface):
    """Parse `route -n get <SUT>`. Direct link only: no gateway, expected interface."""
    fields = {}
    for line in text.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            fields.setdefault(key.strip(), value.strip())
    _require("gateway" not in fields, "direct link required; gateway route refused")
    _require(fields.get("interface") == expected_interface, "route leaves the expected LAN interface")
    _require("destination" in fields, "route destination missing")
    return {"destination": fields["destination"], "interface": fields["interface"]}


def parse_top_cpu(text):
    """Return the last CPU sample from `top -l 2 -n 0` (the first sample is an average)."""
    samples = _CPU_RE.findall(text)
    _require(samples, "no CPU sample")
    user, sys_pct, idle = (float(v) for v in samples[-1])
    return {"user_pct": user, "sys_pct": sys_pct, "idle_pct": idle}


def parse_vm_stat(text):
    """Return page size and byte totals from `vm_stat`."""
    size = _PAGE_SIZE_RE.search(text)
    _require(size, "vm_stat page size missing")
    page = int(size.group(1))
    pages = {name.strip(): int(value) for name, value in _PAGE_RE.findall(text)}
    _require("free" in pages and "occupied by compressor" in pages, "vm_stat counters missing")
    return {
        "page_size": page,
        "free_bytes": pages["free"] * page,
        "compressor_bytes": pages["occupied by compressor"] * page,
    }


def parse_memory_pressure(text):
    match = _PRESSURE_RE.search(text)
    _require(match, "memory_pressure free percentage missing")
    return int(match.group(1))


def parse_swapusage(text):
    match = _SWAP_RE.search(text)
    _require(match, "swap usage missing")
    return float(match.group(1))


def parse_meminfo(text):
    """Return Linux memory and swap totals in bytes from /proc/meminfo."""
    values = {key: int(value) * 1024 for key, value in _MEMINFO_RE.findall(text)}
    for key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
        _require(key in values, f"meminfo {key} missing")
    return {
        "mem_total_bytes": values["MemTotal"],
        "mem_available_bytes": values["MemAvailable"],
        "swap_total_bytes": values["SwapTotal"],
        "swap_free_bytes": values["SwapFree"],
    }


def parse_linux_route(text, local, peer, expected_device):
    """Validate `ip -j route get <Mac>` on the SUT, reusing the official link validator."""
    rows = json.loads(text)
    link.validate_route(rows, local, peer)
    _require(rows[0].get("dev") == expected_device, "SUT route leaves the expected LAN device")
    return {"dst": peer, "dev": expected_device, "prefsrc": local}


def _normalise_address(raw):
    address = raw.strip("[]").split("%", 1)[0]
    return address


def parse_ss_listeners(text):
    """Return (address, port) pairs for LISTEN rows from `ss -ltn`."""
    listeners = []
    for line in text.splitlines():
        fields = line.split()
        if not fields or fields[0] != "LISTEN":
            continue
        address, _, port = fields[3].rpartition(":")
        listeners.append((_normalise_address(address), int(port)))
    return listeners


def _is_loopback(address):
    return address.startswith("127.") or address == "::1"


def check_listeners(listeners, approved_ports, lan_address):
    """Refuse wildcard exposure of approved ports, Docker TCP sockets and off-LAN binds."""
    lan = private_lan_address(lan_address)
    approved = set(approved_ports)
    for address, port in listeners:
        if port in DOCKER_TCP_PORTS:
            raise ValueError(f"Docker TCP management socket listening on {port}")
        if _is_loopback(address):
            continue
        if address in WILDCARD_ADDRESSES:
            _require(port in ALLOWED_WILDCARD_PORTS, f"wildcard listener on port {port}")
            continue
        _require(address == lan, f"listener bound to non-LAN address {address}:{port}")
        _require(port in approved or port == SSH_PORT, f"unexpected LAN listener on {port}")


def check_ufw(text):
    _require("ENABLED=yes" in text.splitlines(), "UFW must remain enabled")


def admit_origin(origin, address, approved_ports):
    """Admit exactly one canonical http origin: the SUT LAN address and an approved port."""
    host = private_lan_address(address)
    parts = urlsplit(origin)
    _require(parts.scheme == "http", "http origin required")
    _require(parts.username is None and parts.password is None, "credentials in origin refused")
    _require(parts.path == "" and not parts.query and not parts.fragment, "origin must have no path")
    _require(parts.hostname == host, "origin host differs from admitted SUT LAN address")
    port = parts.port
    _require(port is not None and port in set(approved_ports), "origin port not approved")
    _require(origin == f"http://{host}:{port}", "origin must be canonical")
    return {"origin": origin, "port": port, "address": host}


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def mac_receipt(*, route, cpu, memory, pressure_free_pct, swap_used_mb, nonce):
    """Build a macOS Generator observation. Fingerprint binds the observations to a session nonce."""
    observations = {
        "route": route,
        "cpu": cpu,
        "memory": memory,
        "memory_pressure_free_pct": pressure_free_pct,
        "swap_used_mb": swap_used_mb,
    }
    return {
        "kind": MAC_OBSERVATION_KIND,
        "status": "OBSERVED_REVIEW_REQUIRED",
        "ranked_ready": False,
        "os": "macOS",
        "observations": observations,
        "fingerprint": hashlib.sha256((nonce + ":" + _digest(observations)).encode()).hexdigest(),
    }
