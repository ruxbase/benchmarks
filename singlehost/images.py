"""Build the disposable images and refuse anything that would run under emulation."""
from __future__ import annotations

import json
from pathlib import Path

from bench import ROOT
from singlehost.cleanup import IMAGE_LABEL, check_project
from singlehost.doctor import NATIVE_ARCHES
from singlehost.proc import Runner, StackError, checked, execute

BUILD_TIMEOUT = 3600
PULL_TIMEOUT = 1800


def _build(runner: Runner, project: str, tag: str, context: Path, label: str, *extra: str) -> str:
    checked(runner, ["docker", "build", "--quiet", "--label", f"{IMAGE_LABEL}={project}",
                     "--tag", tag, *extra, str(context)], label, timeout=BUILD_TIMEOUT)
    return tag


def _pinned_bases() -> list[str]:
    """Build args from the config, so it stays the one place that pins our base images."""
    pins = json.loads((ROOT / "configs/single-host.json").read_text())["images"]
    return ["--build-arg", f"GO_BUILDER_IMAGE={pins['go_builder']}",
            "--build-arg", f"RUNTIME_IMAGE={pins['runtime']}"]


def build_app(project: str, source: dict, runner: Runner = execute) -> str:
    revision = source["revision"]
    return _build(runner, check_project(project), f"{project}-app:{revision[:12]}", source["path"],
                  "engine image build", "--build-arg", f"RUXBASE_SOURCE_REVISION={revision}")


def build_goext(project: str, source: dict, runner: Runner = execute) -> str:
    return _build(runner, check_project(project), f"{project}-goext:{source['revision'][:12]}",
                  ROOT / "extensions/goapp", "Go extension image build",
                  "--build-context", f"engine={source['path']}", *_pinned_bases())


def build_loadgen(project: str, runner: Runner = execute) -> str:
    return _build(runner, check_project(project), f"{project}-loadgen:local", ROOT / "loadgen",
                  "load generator image build", *_pinned_bases())


def pull(image: str, runner: Runner = execute) -> str:
    """Pull a digest-pinned image unless the server already has exactly that content."""
    try:
        checked(runner, ["docker", "image", "inspect", "--format", "{{.Id}}", image], "image inspect")
        return image
    except StackError:
        pass
    checked(runner, ["docker", "pull", "--quiet", image], "image pull", timeout=PULL_TIMEOUT)
    return image


def verify_native(images: dict[str, str], arch: str, runner: Runner = execute) -> dict[str, str]:
    """Return {name: image id}; refuse unsupported servers and foreign-architecture images."""
    if arch not in NATIVE_ARCHES:
        raise StackError(f"unsupported architecture {arch}; only amd64 and arm64 are supported")
    result = {}
    for name, image in images.items():
        output = checked(runner, ["docker", "image", "inspect", "--format",
                                  "{{.Id}} {{.Architecture}}", image], "image inspect")
        image_id, actual = output.split()
        if actual != arch:
            raise StackError(f"the {name} image is {actual} but the server is {arch}; "
                             "emulated runs are refused")
        result[name] = image_id
    return result
