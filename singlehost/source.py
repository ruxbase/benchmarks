"""Resolve an engine revision into a clean, verified checkout in the private cache."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

import sources
from singlehost.proc import (CommandError, Runner, StackError, cache_home, checked, execute,
                             private_dir)

PLATFORM = "ruxbase"
FETCH_TIMEOUT = 600
GIT_TIMEOUT = 120
FULL_SHA = re.compile(r"[0-9a-f]{40}")
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
DIGEST_PINNED = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*@sha256:[a-f0-9]{64}")


class SourceError(StackError):
    pass


def validate_revision(revision: str) -> str:
    if not isinstance(revision, str) or not REF.fullmatch(revision) or ".." in revision:
        raise SourceError("invalid revision")
    return revision


def postgres_image(override: str | None, default: str) -> str:
    image = override or default
    if not DIGEST_PINNED.fullmatch(image):
        raise SourceError("the PostgreSQL image must be pinned by digest (name@sha256:...)")
    return image


def _git_env() -> dict:
    # Ignore user and system git configuration: it can rewrite URLs, filters and line endings.
    kept = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return {**kept, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull}


def _git(runner: Runner, directory: Path, *args: str, timeout: float = GIT_TIMEOUT) -> str:
    command = ["git", "-C", str(directory), "-c", "core.hooksPath=" + os.devnull, *args]
    return checked(runner, command, f"git {args[0]}", timeout=timeout, env=_git_env()).strip()


def _identity(runner: Runner, directory: Path) -> tuple[str, str]:
    return (_git(runner, directory, "rev-parse", "HEAD^{commit}"),
            _git(runner, directory, "rev-parse", "HEAD^{tree}"))


def _is_clean(runner: Runner, directory: Path) -> bool:
    # Ignored files count too: they can still enter the Docker build context.
    return not _git(runner, directory, "status", "--porcelain", "--untracked-files=all",
                    "--ignored")


def _local_origin(runner: Runner, checkout: str, needs_clean_head: bool) -> str:
    path = Path(checkout).expanduser()
    if not path.is_dir():
        raise SourceError("the checkout does not exist")
    path = path.resolve()
    if Path(_git(runner, path, "rev-parse", "--show-toplevel")).resolve() != path:
        raise SourceError("the checkout must be a repository root")
    if needs_clean_head and _git(runner, path, "status", "--porcelain", "--untracked-files=all"):
        raise SourceError("the checkout has uncommitted changes")
    return str(path)


def checkout_revision(checkout: str, runner: Runner = execute) -> str:
    """The commit that a --checkout without a --revision selects: its clean HEAD."""
    return _identity(runner, Path(_local_origin(runner, checkout, True)))[0]


def _fetch(runner: Runner, origin: str, wanted: str, base: Path) -> Path:
    """Fetch one commit into a new directory; it is renamed into place only when complete."""
    work = Path(tempfile.mkdtemp(prefix=".fetch-", dir=base))
    try:
        _git(runner, work, "init", "--quiet")
        _git(runner, work, "fetch", "--quiet", "--no-tags", "--depth=1", origin, wanted,
             timeout=FETCH_TIMEOUT)
        _git(runner, work, "checkout", "--quiet", "--detach", "FETCH_HEAD")
        return work
    except CommandError as exc:
        shutil.rmtree(work, ignore_errors=True)
        raise SourceError(f"cannot fetch the requested revision ({exc})") from exc
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def _reusable(runner: Runner, path: Path, commit: str) -> bool:
    if not path.is_dir():
        return False
    try:
        return _identity(runner, path)[0] == commit and _is_clean(runner, path)
    except StackError:
        return False


def _install(runner: Runner, work: Path, base: Path) -> tuple[Path, str, str]:
    commit, tree = _identity(runner, work)
    target = base / commit
    if _reusable(runner, target, commit):
        shutil.rmtree(work)
    else:
        shutil.rmtree(target, ignore_errors=True)
        os.replace(work, target)
    return target, commit, tree


def resolve(revision: str | None = None, *, checkout: str | None = None,
            source_lock: str | None = None, home: Path | None = None,
            runner: Runner = execute) -> dict[str, Any]:
    """Return {path, revision, tree, locked}. The source lock is only ever read.

    A --checkout is a fetch origin, so the build context never contains its ignored files.
    """
    pin = sources.load_lock(source_lock)["platforms"][PLATFORM]
    base = private_dir((home or cache_home()) / "checkouts")
    default = "HEAD" if checkout else pin["commit"]
    wanted = validate_revision(revision or default)
    path = base / wanted
    if FULL_SHA.fullmatch(wanted) and _reusable(runner, path, wanted):
        commit, tree = _identity(runner, path)
    else:
        origin = (_local_origin(runner, checkout, revision is None) if checkout
                  else f"https://github.com/{pin['repository']}.git")
        path, commit, tree = _install(runner, _fetch(runner, origin, wanted, base), base)
    if FULL_SHA.fullmatch(wanted) and commit != wanted:
        raise SourceError("the fetched commit is not the requested revision")
    locked = commit == pin["commit"]
    if locked and tree != pin["tree"]:
        raise SourceError("the locked revision does not have the locked tree")
    if not _is_clean(runner, path):
        raise SourceError("the cached checkout is not clean")
    return {"path": path, "revision": commit, "tree": tree, "locked": locked}
