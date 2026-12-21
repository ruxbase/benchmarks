"""Explicit local-LAN diagnostic authorization (owner directive, 2026-12-21).

A separate path from the GitHub-hosted check and from the VPS slice check. It never reads or sets
GITHUB_* variables. All of these must hold before a medium seed: the owner's LAN marker in the
environment, no shared timing envelope, a disposable rbbench- compose project, the pinned local
host identity (machine-id), and the effective per-container limits of that project, read from
`docker inspect`: app 2 CPU / 2 GiB, postgres 3 CPU / 4 GiB, both with zero swap and no cgroup parent.
"""
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

ENV_FLAG = "BENCH_LAN_DIAGNOSTIC_AUTHORIZATION"
HOST_IDENTITY = Path(__file__).resolve().parent / "configs" / "lan-diagnostic" / "host-identity.json"
MACHINE_ID_PATH = Path("/etc/machine-id")
PROJECT_PATTERN = re.compile(r"rbbench-[a-f0-9]{12}")
GIB = 1024**3
CPU_NANO = 10**9
REQUIRED_LIMITS = {"app": (2 * CPU_NANO, 2 * GIB), "postgres": (3 * CPU_NANO, 4 * GIB)}


def check_limits(containers):
    """Raise ValueError unless each service has exactly the recorded CPU/memory split, zero swap
    and no cgroup parent (the per-container envelope, not the slice envelope)."""
    by_service = {c["service"]: c for c in containers}
    if set(by_service) != set(REQUIRED_LIMITS):
        raise ValueError("services do not match the expected app and postgres pair")
    for service, (nano, memory) in REQUIRED_LIMITS.items():
        c = by_service[service]
        if c["nano_cpus"] != nano or c["memory"] != memory:
            raise ValueError(f"{service} CPU or memory limit differs from the 5 CPU / 6 GiB split")
        if c["memory_swap"] != memory:
            raise ValueError(f"{service} allows swap; zero swap is required")
        if c["cgroup_parent"]:
            raise ValueError(f"{service} sets a cgroup parent; the per-container envelope is required")


def parse_inspect(inspect_json):
    """Map `docker inspect` output to the fields the limit check uses."""
    return [{"service": item["Config"]["Labels"]["com.docker.compose.service"],
             "nano_cpus": item["HostConfig"]["NanoCpus"],
             "memory": item["HostConfig"]["Memory"],
             "memory_swap": item["HostConfig"]["MemorySwap"],
             "cgroup_parent": item["HostConfig"]["CgroupParent"]} for item in inspect_json]


def inspect_containers(project):
    """Read-only: the running containers of one disposable project and their effective limits."""
    ids = subprocess.run(["docker", "ps", "-q", "--filter",
                          f"label=com.docker.compose.project={project}"],
                         capture_output=True, text=True, check=True, timeout=30).stdout.split()
    if not ids:
        raise ValueError("no running containers for the disposable project")
    out = subprocess.run(["docker", "inspect", *ids], capture_output=True, text=True,
                         check=True, timeout=30).stdout
    return parse_inspect(json.loads(out))


def check(environ, shared, machine_id, containers, identity, project):
    """Raise ValueError unless every LAN diagnostic seed condition holds.

    `containers` may be a callable so that Docker is queried only after the marker, envelope,
    project and identity checks pass."""
    if environ.get(ENV_FLAG) != identity["authorization_marker"]:
        raise ValueError("LAN diagnostic seed requires the explicit owner authorization marker")
    if shared:
        raise ValueError("LAN diagnostic seed refuses a shared timing envelope")
    if not (project and PROJECT_PATTERN.fullmatch(project)):
        raise ValueError("LAN diagnostic seed requires a disposable rbbench- compose project")
    if machine_id != identity["machine_id"]:
        raise ValueError("host identity does not match the pinned local SUT")
    check_limits(containers() if callable(containers) else containers)


def load_identity(path=None):
    """Pinned identity for this host. Deployed out of band (gitignored); absent means refuse."""
    path = HOST_IDENTITY if path is None else path
    if not Path(path).is_file():
        raise ValueError("no pinned host identity on this host; LAN diagnostic seed refused")
    return json.loads(Path(path).read_text())


def check_lan_origin(origin, identity):
    """Return the origin only when it is the pinned LAN bind and port, as a bare HTTP origin."""
    u = urlsplit(origin)
    if u.scheme != "http" or u.username or u.password or u.path or u.query or u.fragment:
        raise ValueError("LAN origin must be a bare literal HTTP origin")
    if u.hostname != identity["lan_bind"] or u.port != identity["lan_port"]:
        raise ValueError("origin is not the pinned LAN bind and port")
    if origin != f"http://{u.hostname}:{u.port}":
        raise ValueError("LAN origin must be canonical")
    return origin


def read_machine_id(path=MACHINE_ID_PATH):
    return Path(path).read_text().strip()
