"""Subprocess, private-file and cache-directory helpers shared by the stack modules."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Callable

HOME_ENV = "RUXBENCH_HOME"
DEFAULT_TIMEOUT = 120
PRIVATE_DIR = 0o700
PRIVATE_FILE = 0o600

Runner = Callable[..., subprocess.CompletedProcess]


class StackError(RuntimeError):
    """An expected failure whose message is safe to show: no paths, secrets or server output."""


class CommandError(StackError):
    def __init__(self, label: str, returncode: int, stderr: str = "", stdout: str = "") -> None:
        super().__init__(f"{label} failed (exit {returncode})")
        self.returncode = returncode
        self.stderr = stderr  # For private logs only.
        self.stdout = stdout


class CommandTimeout(StackError):
    pass


def execute(args: list[str], *, stdin: str | None = None, timeout: float = DEFAULT_TIMEOUT,
            env: dict | None = None) -> subprocess.CompletedProcess:
    """The only place that starts a process. Argument lists only, never a shell."""
    return subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout,
                          env=env, check=False)


def checked(runner: Runner, args: list[str], label: str, **kwargs: Any) -> str:
    try:
        result = runner(args, **kwargs)
    except subprocess.TimeoutExpired:
        raise CommandTimeout(f"{label} timed out") from None
    except FileNotFoundError:
        raise StackError(f"{label} failed: {args[0]} is not installed") from None
    if result.returncode != 0:
        raise CommandError(label, result.returncode, result.stderr or "", result.stdout or "")
    return result.stdout


def private_dir(path: Path) -> Path:
    path.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.getuid():
        raise StackError("the cache directory must be a real directory owned by the current user")
    path.chmod(PRIVATE_DIR)
    return path


def cache_home() -> Path:
    configured = os.environ.get(HOME_ENV)
    path = Path(configured).expanduser() if configured else Path.home() / ".cache" / "ruxbench"
    if not path.is_absolute():
        raise StackError(f"{HOME_ENV} must be an absolute path")
    return private_dir(path)


def write_private(path: Path, text: str) -> None:
    """Atomic 0600 write; readers never see a partial or world-readable file."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # mkstemp is 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def write_private_json(path: Path, value: Any) -> None:
    write_private(path, json.dumps(value, indent=2, sort_keys=True) + "\n")
