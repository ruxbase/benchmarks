"""Host prerequisites and facts. Read-only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
from typing import Any

from singlehost.proc import Runner, StackError, cache_home, checked, execute

MIN_PYTHON = (3, 10)
MIN_FREE_BYTES = 10 * 1024 ** 3
MIB = 1024 ** 2
NATIVE_ARCHES = ("amd64", "arm64")
PASS, FAIL, DEV_ONLY = "PASS", "FAIL", "DEV_ONLY"


def docker_facts(runner: Runner = execute) -> dict[str, Any]:
    info = json.loads(checked(runner, ["docker", "info", "--format", "{{json .}}"], "docker info"))
    arch = checked(runner, ["docker", "version", "--format", "{{.Server.Arch}}"], "docker version")
    return {"os": info.get("OSType"), "arch": arch.strip(), "cpus": info.get("NCPU"),
            "memory_bytes": info.get("MemTotal"), "kernel_release": info.get("KernelVersion"),
            "docker_version": info.get("ServerVersion"), "cgroup_version": info.get("CgroupVersion"),
            "root_dir": info.get("DockerRootDir"), "desktop": "Desktop" in
            str(info.get("OperatingSystem"))}


def _physical_disks(sys_root: Path, device: Path) -> set[str] | None:
    """Names of the whole disks behind a block device; None when it cannot be followed."""
    slaves = device / "slaves"
    names = sorted(p.name for p in slaves.iterdir()) if slaves.is_dir() else []
    if names:
        found = [_physical_disks(sys_root, (sys_root / "class/block" / n).resolve()) for n in names]
        return None if None in found else set().union(*found)
    if (device / "partition").exists():
        device = device.parent
    return {device.name} if (sys_root / "block" / device.name).exists() else None


def disk_type(path: str | None, *, sys_root: str = "/sys", cpuinfo: str = "/proc/cpuinfo",
              device: int | None = None) -> str:
    """HDD, SSD or NVMe only for bare-metal disks; a guest's rotational flag proves nothing."""
    root = Path(sys_root)
    try:
        if re.search(r"^flags\s*:.*\bhypervisor\b", Path(cpuinfo).read_text(), re.MULTILINE):
            return "UNKNOWN"
        number = os.stat(path or "").st_dev if device is None else device
        link = root / "dev/block" / f"{os.major(number)}:{os.minor(number)}"
        disks = _physical_disks(root, link.resolve(strict=True))
        kinds = {_disk_kind(root, name) for name in disks or ()}
    except OSError:
        return "UNKNOWN"
    return kinds.pop() if len(kinds) == 1 else "UNKNOWN"


def _disk_kind(root: Path, name: str) -> str:
    if re.fullmatch(r"nvme\d+n\d+", name):
        return "NVMe"
    if not re.fullmatch(r"sd[a-z]+", name):
        return "UNKNOWN"
    flag = (root / "block" / name / "queue/rotational").read_text().strip()
    return {"0": "SSD", "1": "HDD"}.get(flag, "UNKNOWN")


def host_disk_type(facts: dict) -> str:
    if platform.system() != "Linux" or facts["desktop"]:
        return "UNKNOWN"
    return disk_type(facts["root_dir"])


def _check(name: str, passed: object, detail: str, failure: str = FAIL) -> dict:
    return {"name": name, "status": PASS if passed else failure, "detail": detail}


def _tool(runner: Runner, name: str, args: list[str]) -> dict:
    try:
        return _check(name, True, checked(runner, args, name, timeout=30).strip())
    except StackError as exc:
        return _check(name, False, str(exc))


def _capacity(facts: dict, resources: dict) -> list[dict]:
    cpus = sum(s["cpus"] for s in resources.values())
    memory = sum(s["memory_mib"] for s in resources.values())
    available = (facts["memory_bytes"] or 0) // MIB
    return [
        _check("cpu_budget", (facts["cpus"] or 0) >= cpus,
               f"{facts['cpus']} available, profile needs {cpus}"),
        _check("memory_budget", available >= memory,
               f"{available} MiB available, profile needs {memory} MiB"),
    ]


def _docker_checks(runner: Runner, resources: dict, system: str) -> list[dict]:
    try:
        facts = docker_facts(runner)
    except (StackError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, StackError) else "unreadable docker info"
        return [_check("docker", False, detail)]
    native = system == "Linux" and not facts["desktop"]
    return [
        _check("docker", True, f"server {facts['docker_version']}"),
        _check("server_os", facts["os"] == "linux", str(facts["os"])),
        _check("architecture", facts["arch"] in NATIVE_ARCHES, facts["arch"]),
        _check("cgroup_v2", facts["cgroup_version"] == "2", f"cgroup v{facts['cgroup_version']}"),
        *_capacity(facts, resources),
        _check("host_metrics", native, "cgroup metrics readable on this host" if native else
               "Docker runs in a VM: correctness runs only, cgroup metrics are NOT_MEASURED",
               DEV_ONLY),
    ]


def doctor(resource_profile: str = "standard", *, runner: Runner = execute,
           system: str | None = None) -> dict[str, Any]:
    from singlehost import profiles
    known = profiles.load_config()["resource_profiles"]
    profiles.require(resource_profile in known, "unknown resource profile")
    free = shutil.disk_usage(cache_home()).free
    checks = [
        _check("python", sys.version_info >= MIN_PYTHON, platform.python_version()),
        _tool(runner, "git", ["git", "--version"]),
        _tool(runner, "docker_compose", ["docker", "compose", "version", "--short"]),
        _check("free_disk", free >= MIN_FREE_BYTES, f"{free // 1024 ** 3} GiB free in the cache"),
        *_docker_checks(runner, known[resource_profile], system or platform.system()),
    ]
    statuses = {check["status"] for check in checks}
    status = FAIL if FAIL in statuses else DEV_ONLY if DEV_ONLY in statuses else PASS
    return {"status": status, "resource_profile": resource_profile, "checks": checks}
