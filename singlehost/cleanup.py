"""Ownership ledger and removal of only the Docker resources this tool created."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any, Iterator

from singlehost.proc import (PRIVATE_FILE, Runner, StackError, cache_home, checked, execute,
                             host_lock, private_dir, write_private_json)

PROJECT = re.compile(r"rbsh-[0-9a-f]{12}")
COMPOSE_LABEL = "com.docker.compose.project"
IMAGE_LABEL = "com.ruxbench.project"
STATE_NAME = "state.json"
# kind -> (list arguments, label, remove arguments); containers go first, they hold the others.
KINDS = {
    "containers": (["ps", "-a", "--no-trunc", "--format", "{{.ID}}"], COMPOSE_LABEL, ["rm", "-f"]),
    "volumes": (["volume", "ls", "--format", "{{.Name}}"], COMPOSE_LABEL, ["volume", "rm"]),
    "networks": (["network", "ls", "--no-trunc", "--format", "{{.ID}}"], COMPOSE_LABEL,
                 ["network", "rm"]),
    "images": (["image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}"], IMAGE_LABEL,
               ["image", "rm"]),
}


def check_project(project: object) -> str:
    if not isinstance(project, str) or not PROJECT.fullmatch(project):
        raise StackError("refusing a project name that this tool did not generate")
    return project


@contextmanager
def _ledger(home: Path) -> Iterator[list[dict]]:
    """Yield the recorded projects under an exclusive lock and save them afterwards."""
    fd = os.open(home / ".state.lock", os.O_RDWR | os.O_CREAT, PRIVATE_FILE)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        projects = recorded(home)
        yield projects
        write_private_json(home / STATE_NAME, {"schema": 1, "projects": projects})
    finally:
        os.close(fd)


def recorded(home: Path) -> list[dict]:
    path = home / STATE_NAME
    if not path.exists():
        return []
    try:
        projects = json.loads(path.read_text())["projects"]
        for entry in projects:
            check_project(entry["project"])
    except (ValueError, KeyError, TypeError):
        raise StackError("the state file is unreadable; nothing was removed") from None
    return projects


def record_project(home: Path, project: str) -> None:
    """Must be called before the first Docker resource of the project is created."""
    check_project(project)
    with _ledger(home) as projects:
        projects.append({"project": project, "created_unix": int(time.time())})


def stack_dir(home: Path, project: str) -> Path:
    return home / "stacks" / check_project(project)


def _owned(runner: Runner, project: str) -> dict[str, list[str]]:
    found = {}
    for kind, (listing, label, _) in KINDS.items():
        output = checked(runner, ["docker", *listing, "--filter", f"label={label}={project}"],
                         f"listing {kind}")
        found[kind] = sorted(set(output.split()))
    return found


def _remove_files(directory: Path) -> None:
    """The directory holds credentials, so a failed removal keeps the project recorded."""
    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        if directory.exists():
            raise StackError("a private stack directory changed while it was removed; run "
                             "cleanup again") from None
    except OSError as exc:
        raise StackError(f"a private stack directory could not be removed ({type(exc).__name__}); "
                         "the project stays recorded, run cleanup again") from exc


def remove_project(project: str, *, home: Path, dry_run: bool = False,
                   runner: Runner = execute) -> dict[str, Any]:
    check_project(project)
    if project not in {entry["project"] for entry in recorded(home)}:
        raise StackError("refusing a project that is not in the state file")
    owned = _owned(runner, project)
    if dry_run:
        return {"project": project, "removed": False, **owned}
    for kind, (_, _, remove) in KINDS.items():
        if owned[kind]:
            checked(runner, ["docker", *remove, *owned[kind]], f"removing {kind}", timeout=300)
    _remove_files(stack_dir(home, project))
    with _ledger(home) as projects:
        projects[:] = [entry for entry in projects if entry["project"] != project]
    return {"project": project, "removed": True, **owned}


def cleanup(*, dry_run: bool = False, project: str | None = None, home: Path | None = None,
            runner: Runner = execute) -> dict[str, Any]:
    """Remove recorded projects only. Cached checkouts and snapshots are kept.

    Refused while a run holds the host lock: its stack is recorded too."""
    if dry_run:
        return _cleanup(True, project, home, runner)
    with host_lock():
        return _cleanup(False, project, home, runner)


def _cleanup(dry_run: bool, project: str | None, home: Path | None,
             runner: Runner) -> dict[str, Any]:
    home = private_dir(home) if home else cache_home()
    names = [check_project(project)] if project else [e["project"] for e in recorded(home)]
    return {"dry_run": dry_run,
            "projects": [remove_project(name, home=home, dry_run=dry_run, runner=runner)
                         for name in names]}
