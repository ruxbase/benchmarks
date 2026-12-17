#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN compose transforms: zero swap, private LAN publish, envelope.

These functions return new models for the local profile only. The official
deployment model and its validators are not changed. Official inventory runs
on the loopback model first; the transforms then apply the local-profile needs.
"""

import copy
import ipaddress

LOOPBACK = "127.0.0.1"
GIB = 1024 ** 3
COMMON_CPU_CORES = 5
COMMON_MEMORY_BYTES = 6 * GIB
PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def private_lan_address(value):
    """Return the canonical RFC1918 IPv4 literal, or refuse anything else."""
    try:
        address = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, TypeError) as exc:
        raise ValueError("LAN address must be an IPv4 literal") from exc
    if address.is_loopback or not any(address in network for network in PRIVATE_NETWORKS):
        raise ValueError("LAN address must be RFC1918 private")
    return str(address)


def zero_swap(model):
    """Set memswap_limit equal to mem_limit for every service: no swap inside the envelope."""
    out = copy.deepcopy(model)
    for name, service in out["services"].items():
        limit = service.get("mem_limit")
        if type(limit) is not int or limit <= 0:
            raise ValueError(f"{name}: integer mem_limit required for zero swap")
        service["memswap_limit"] = limit
    return out


def publish_on_lan(model, lan_address, approved_ports):
    """Rebind approved loopback published ports to the SUT LAN address.

    Every published port must be approved and currently bound to loopback.
    At least one port must match, so a stale or empty model fails closed.
    """
    lan = private_lan_address(lan_address)
    approved = {int(port) for port in approved_ports}
    out = copy.deepcopy(model)
    moved = 0
    for name, service in out["services"].items():
        for binding in service.get("ports", []):
            published = int(binding["published"])
            if published not in approved:
                raise ValueError(f"{name}: unapproved published port {published}")
            if binding.get("host_ip") != LOOPBACK:
                raise ValueError(f"{name}: published port must start on loopback")
            binding["host_ip"] = lan
            moved += 1
    if moved == 0:
        raise ValueError("no approved published port found")
    return out


def check_envelope(model):
    """Refuse a model whose per-service limits exceed the common envelope in total."""
    cpus = 0
    memory = 0
    for name, service in model["services"].items():
        cpu = service.get("cpus")
        limit = service.get("mem_limit")
        if type(limit) is not int or limit <= 0:
            raise ValueError(f"{name}: integer mem_limit required")
        if isinstance(cpu, bool) or not isinstance(cpu, (int, float)) or cpu <= 0:
            raise ValueError(f"{name}: positive cpus required")
        cpus += cpu
        memory += limit
    if cpus > COMMON_CPU_CORES:
        raise ValueError(f"CPU limits {cpus} exceed common envelope {COMMON_CPU_CORES}")
    if memory > COMMON_MEMORY_BYTES:
        raise ValueError("memory limits exceed common envelope 6 GiB")
    return {"cpus": cpus, "memory_bytes": memory}
