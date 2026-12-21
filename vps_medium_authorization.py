"""Explicit VPS diagnostic authorization for the canonical medium fixture seed.

A separate path from the GitHub-hosted runner check. It never reads or sets GITHUB_*
variables. All of these must hold: the owner's marker in the environment, a pinned host
identity (machine-id), the verified rbbenchbudget slice limits, no shared timing envelope,
and a disposable rbbench- compose project.
"""
import json
import re
from pathlib import Path

ENV_FLAG = "BENCH_VPS_MEDIUM_AUTHORIZATION"
HOST_IDENTITY = Path(__file__).resolve().parent / "configs" / "vps-diagnostic" / "host-identity.json"
MACHINE_ID_PATH = Path("/etc/machine-id")
SLICE_DIR = Path("/sys/fs/cgroup/rbbenchbudget.slice")
PROJECT_PATTERN = re.compile(r"rbbench-[a-f0-9]{12}")


def read_host_facts(machine_id_path=MACHINE_ID_PATH, slice_dir=SLICE_DIR, slice_names=("cpu.max", "memory.max", "memory.swap.max")):
    """Read the live host identity and slice limits. Read-only."""
    slice_values = {name: (slice_dir / name).read_text().strip() for name in slice_names}
    return {"machine_id": Path(machine_id_path).read_text().strip(), "slice": slice_values}


def check(env, shared, facts, identity, project=None):
    """Raise ValueError unless every VPS medium-seed condition holds.

    `facts` may be a callable so the host is read only after the marker and envelope checks pass.
    """
    marker = identity["authorization_marker"]
    if env.get(ENV_FLAG) != marker:
        raise ValueError("VPS medium seed requires the explicit owner authorization marker")
    if shared:
        raise ValueError("VPS medium seed refuses a shared timing envelope")
    if not (project and PROJECT_PATTERN.fullmatch(project)):
        raise ValueError("VPS medium seed requires a disposable rbbench- compose project")
    facts = facts() if callable(facts) else facts
    if facts["machine_id"] != identity["machine_id"]:
        raise ValueError("host identity does not match the pinned disposable SUT")
    if facts["slice"] != identity["slice"]:
        raise ValueError("resource slice is not the verified 5 CPU / 6 GiB / 0 swap envelope")


def load_identity(path=HOST_IDENTITY):
    """Pinned identity for this host. Deployed out of band (gitignored); absent means refuse."""
    if not Path(path).is_file():
        raise ValueError("no pinned host identity on this host; VPS medium seed refused")
    return json.loads(Path(path).read_text())
