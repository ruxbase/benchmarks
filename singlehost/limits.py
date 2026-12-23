"""Prove that the requested CPU, memory and swap limits are the effective ones."""
from __future__ import annotations

import json
from typing import Any

from singlehost.proc import Runner, StackError, checked, execute

MIB = 1024 ** 2
NANO = 1_000_000_000
CGROUP_FILES = ("cpu.max", "memory.max", "memory.swap.max")
INSPECT = ('{"cpus":{{json .HostConfig.NanoCpus}},"memory":{{json .HostConfig.Memory}},'
           '"memory_swap":{{json .HostConfig.MemorySwap}},"cpuset":{{json .HostConfig.CpusetCpus}}}')


def parse_cgroup(text: str) -> dict[str, float | int | None]:
    """Parse the three files in CGROUP_FILES order; None means the kernel has no limit."""
    lines = text.split("\n")
    quota, period = lines[0].split()
    memory, swap = lines[1].strip(), lines[2].strip()
    return {"cpus": None if quota == "max" else int(quota) / int(period),
            "memory_bytes": None if memory == "max" else int(memory),
            "swap_bytes": None if swap == "max" else int(swap)}


def verify_service(container: str, wanted: dict, runner: Runner = execute) -> dict[str, Any]:
    configured = json.loads(checked(runner, ["docker", "inspect", "--format", INSPECT, container],
                                    "docker inspect"))
    memory = wanted["memory_mib"] * MIB
    declared = (configured["cpus"] == round(wanted["cpus"] * NANO)
                and configured["memory"] == configured["memory_swap"] == memory
                and configured["cpuset"] == wanted.get("cpuset", ""))
    paths = [f"/sys/fs/cgroup/{name}" for name in CGROUP_FILES]
    try:
        effective = parse_cgroup(checked(runner, ["docker", "exec", container, "cat", *paths],
                                         "reading cgroup limits"))
    except (StackError, ValueError, IndexError, ZeroDivisionError):
        return {"cpus": "NOT_MEASURED", "memory_bytes": "NOT_MEASURED",
                "swap_bytes": "NOT_MEASURED", "verified": False}
    matches = effective == {"cpus": wanted["cpus"], "memory_bytes": memory, "swap_bytes": 0}
    shown = {k: "UNLIMITED" if v is None else v for k, v in effective.items()}
    return {**shown, "verified": declared and matches}


def verify_limits(containers: dict[str, str], resources: dict, runner: Runner = execute) -> dict:
    """k6, when present, takes the load generator's place and has the same limits."""
    result = {service: verify_service(container, resources.get(service, resources["loadgen"]), runner)
              for service, container in containers.items()}
    failed = sorted(name for name, limits in result.items() if not limits["verified"])
    if failed:
        raise StackError(f"effective resource limits differ from the profile: {', '.join(failed)}")
    return result
