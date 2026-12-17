#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN Appwrite profile: official 2.8.0 topology, digest pins and a local seed.

The Compose file is produced by the pinned official installer (PostgreSQL, combined topology,
loopback ports) and is never assembled by hand. The generated inventory must equal the 20
services in the chain candidate; any difference is refused rather than silently reduced.
Every service is pinned to its locked digest, MQTT host publications are restricted to loopback
(the official CI helper), and each service gets zero-swap interim limits inside the common
5 CPU / 6 GiB envelope. The aggregate cgroup check needs the owner-created slice and runs later.

The GitHub-hosted CI guards are not modified and not spoofed. The local medium seed passes its
own admission to seed_appwrite.seed through an explicit parameter.
"""

import argparse
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tests"))  # the official CI helpers are reused unchanged

import competitor_fixtures as fixtures  # noqa: E402
import dataset  # noqa: E402
import live_appwrite_official as official  # noqa: E402
import platform_envelope as pe  # noqa: E402
import registry_provenance as rp  # noqa: E402
import seed_appwrite as app  # noqa: E402

LOCK_PATH = ROOT / "configs" / "local-lan-images.json"
PLATFORM = "appwrite"
PROFILE = "LOCAL_BARE_METAL_LAN"
PROJECT = "rbbench-appwrite-lan"
PROJECT_PATTERN = r"rbbench-[a-z0-9][a-z0-9-]{2,24}"
INSTALLER_IMAGE = "appwrite/appwrite:2.8.0"
GATEWAY_PORT = 18080
APPROVED_PORTS = (18080, 18443, 18883, 18084)
CPU_CEILING = 5
MEMORY_CEILING_MIB = 6 * 1024
MIB = 1024 * 1024
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
PULL_SECONDS = 1500
UP_SECONDS = 600
READY_SECONDS = 600
READY_ATTEMPT_SECONDS = 20  # the API's first boot answered health in 5.02 s; a 5 s budget aborts it
HEALTH_SECONDS = 300
STOP_SECONDS = 180
SETUP_MIN, SETUP_MAX = 600, 3600
DOCKER_GROUP = "docker"
ALLOWED_REASONS = ("official API readiness deadline exceeded", "one platform at a time: other project containers are running",
                   "fresh project required: existing containers, volumes or networks",
                   "approved loopback ports must be free")

# Interim per-service (cpus, memory MiB). Zero swap. Sums to 4.10 CPU and 6016 MiB, inside the envelope
# (owner-approved 2026-12-17 redistribution). Replaced by the owner-created aggregate slice before measured runs.
LIMITS = {
    "appwrite": (0.5, 1024),
    "appwrite-autogravity": (0.05, 128),
    "appwrite-browser": (0.1, 256),
    "appwrite-console": (0.1, 128),
    "appwrite-exiftool": (0.1, 128),
    "appwrite-geo": (0.1, 256),
    "appwrite-mqtt": (0.1, 128),
    "appwrite-realtime": (0.25, 256),
    "appwrite-task-interval": (0.05, 256),
    "appwrite-task-maintenance": (0.05, 256),
    "appwrite-task-scheduler": (0.05, 256),
    "appwrite-worker": (0.25, 256),
    "appwrite-worker-executions": (0.1, 128),
    "appwrite-worker-mails": (0.1, 128),
    "clickhouse": (0.5, 768),
    "openruntimes-executor": (0.25, 256),
    "orchestrator": (0.1, 128),
    "postgresql": (1.0, 1024),
    "redis": (0.1, 128),
    "traefik": (0.25, 128),
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _int(value):
    return int(value) if value is not None else 0


# ---- topology and pins -------------------------------------------------------------------

def requested_images():
    """Service -> image reference the official topology asks for (chain candidate)."""
    rows = rp.load_chain_candidate()["services"]
    return {key.split("/", 1)[1]: row["requested_image"] for key, row in rows.items()
            if key.startswith(PLATFORM + "/")}


def expected_services():
    return set(pe.expected_services(PLATFORM))


def locked_images():
    return json.loads(LOCK_PATH.read_text(encoding="utf-8"))["platforms"][PLATFORM]["images"]


def pinned_ref(ref):
    for entry in locked_images():
        if entry["ref"] == ref:
            pinned = entry["pinned_ref"]
            require(pinned.startswith(ref + "@sha256:"), "locked digest does not match its tag")
            return pinned
    raise ValueError("image not in the locked Appwrite set: " + ref)


def installer_ref():
    return pinned_ref(INSTALLER_IMAGE)


def installer_args(*, folder, uid, gid, docker_gid, installer_ref, project=PROJECT):
    """Official installer, run as the invoking user with only the docker group added."""
    require(uid != 0 and gid != 0, "installer must not run as root")
    require(installer_ref.startswith(INSTALLER_IMAGE + "@sha256:"), "installer must use its pinned digest")
    return DOCKER + ["run", "--rm", "--name", project + "-installer",
                     "--user", f"{uid}:{gid}", "--group-add", str(docker_gid),
                     "-e", "DO_NOT_TRACK=1", "-e", "_APP_VERSION=2.8.0",
                     "-v", "/var/run/docker.sock:/var/run/docker.sock",
                     "-v", f"{folder}:/usr/src/code/appwrite:rw",
                     "--entrypoint", "install", installer_ref,
                     "--interactive=N", "--no-start=true", "--database=postgresql", "--topology=combined",
                     "--http-port=127.0.0.1:18080", "--https-port=127.0.0.1:18443", "--domain=localhost"]


def image_overlay(images):
    """Pin every service to its admitted digest. Refuse any other image or service set."""
    require(set(images) == expected_services(), "image overlay must cover the exact official inventory")
    requested = requested_images()
    lines = ["services:"]
    for name in sorted(images):
        require(images[name] == requested[name], "service requests an image outside the admitted set")
        lines += [f"  {name}:", f'    image: "{pinned_ref(requested[name])}"']
    return "\n".join(lines) + "\n"


def limits_overlay():
    """Interim zero-swap limits. The aggregate slice replaces these before measurement."""
    lines = ["services:"]
    for name in sorted(LIMITS):
        cpus, mib = LIMITS[name]
        lines += [f"  {name}:", f"    cpus: {cpus}", f"    mem_limit: {mib}m", f"    memswap_limit: {mib}m"]
    return "\n".join(lines) + "\n"


def check_generated_model(model):
    """Official predicates on the installer output, before pins are applied."""
    checks = official.compose_checks(model)
    failed = [name for name, passed in checks.items() if not passed]
    require(not failed, "generated compose failed: " + ", ".join(failed))
    require(set(model["services"]) == expected_services(), "official 20-service inventory required")
    return checks


def check_pinned_model(model):
    """Verify the rendered model after pins and limits: inventory, digests, swap, envelope, ports."""
    services = model.get("services")
    require(isinstance(services, dict) and set(services) == expected_services(),
            "official 20-service inventory required")
    requested = requested_images()
    cpus_total = 0.0
    memory_total = 0
    published = set()
    for name, svc in services.items():
        require(svc.get("image") == pinned_ref(requested[name]), "service is not running its locked digest")
        require(svc.get("network_mode") != "host", "host networking refused")
        mem = _int(svc.get("mem_limit"))
        require(mem > 0 and _int(svc.get("memswap_limit")) == mem, "zero-swap memory limit required")
        cpus = float(svc.get("cpus", 0))
        require(cpus > 0, "positive CPU limit required")
        cpus_total += cpus
        memory_total += mem
        for port in svc.get("ports") or []:
            require(isinstance(port, dict) and port.get("host_ip") == "127.0.0.1"
                    and port.get("protocol", "tcp") == "tcp", "non-loopback published port")
            published.add((name, str(port.get("published")), str(port.get("target"))))
    require(published == official.GATEWAY_PORTS, "published ports differ from the approved gateway set")
    require(cpus_total <= CPU_CEILING and memory_total <= MEMORY_CEILING_MIB * MIB,
            "limits exceed the common envelope")
    return {"services": len(services), "cpus": round(cpus_total, 3), "memory_bytes": memory_total,
            "published": sorted(published)}


# ---- outputs and admission ----------------------------------------------------------------

def verify_outputs(folder):
    """Installer outputs must already belong to this user. No privilege or chown is used."""
    folder = Path(folder)
    root = folder.lstat()
    require(stat.S_ISDIR(root.st_mode) and root.st_uid == os.getuid() and stat.S_IMODE(root.st_mode) == 0o700,
            "private installer directory required")
    paths = [folder / name for name in official.GENERATED_FILES]
    for path in paths:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe generated file")
        require(info.st_uid == os.getuid(), "generated file owned by another user refused")
    (folder / ".env").chmod(0o600)
    return {"files_verified": len(paths), "ownership_transfers": 0, "env_mode": "0600"}


def check_admission(*, profile, project, objects, running, busy_ports):
    require(profile == PROFILE, "explicit LOCAL_BARE_METAL_LAN authorization required")
    require(re.fullmatch(PROJECT_PATTERN, project) is not None, "dedicated rbbench project required")
    require(not objects, "fresh project required: existing containers, volumes or networks")
    require(not running, "one platform at a time: other project containers are running")
    require(not busy_ports, "approved loopback ports must be free")


def project_volumes(listing, project):
    return [name for name in listing if name.startswith(project + "_")]


def medium_admission(profile=PROFILE):
    """Local admission for the medium seed. It never reads or spoofs GitHub-hosted provenance."""
    def admit():
        require(profile == PROFILE, "explicit LOCAL_BARE_METAL_LAN authorization required")
        require(os.environ.get("BENCH_SHARED_ENVELOPE") != "true",
                "shared-envelope medium seed refused for the local profile")
    return admit


def _docker_lines(*args):
    return [line for line in official.cmd(DOCKER + list(args), timeout=60).splitlines() if line.strip()]


def project_objects(project):
    containers = _docker_lines("ps", "-aq", "--filter", f"label=com.docker.compose.project={project}")
    volumes = project_volumes(_docker_lines("volume", "ls", "--format", "{{.Name}}"), project)
    networks = project_volumes(_docker_lines("network", "ls", "--format", "{{.Name}}"), project)
    return containers + volumes + networks


def running_other_projects(project):
    labels = _docker_lines("ps", "--format", '{{.Label "com.docker.compose.project"}}')
    return sorted({label for label in labels if label != project})


def busy_ports(ports=APPROVED_PORTS):
    busy = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                busy.append(port)
    return busy


# ---- runtime observation ------------------------------------------------------------------

def local_image_ids(refs):
    ids = {}
    for ref in refs:
        image_id = official.cmd(DOCKER + ["image", "inspect", "--format", "{{.Id}}", ref], timeout=30).strip()
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is not None, "local image identity missing")
        ids[ref] = image_id
    return ids


def observe_runtime(project):
    """Sanitized per-container facts. Environment and mounts are read in memory and never kept."""
    ids = _docker_lines("ps", "-aq", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}")
    if not ids:
        return []
    rows = []
    for item in json.loads(official.cmd(DOCKER + ["inspect", *ids], timeout=60)):
        state, config, host = item["State"], item["Config"], item["HostConfig"]
        health = state.get("Health") or {}
        rows.append({
            "service": config["Labels"].get("com.docker.compose.service"),
            "container_id": item["Id"],
            "state": state["Status"],
            "health": health.get("Status", "none"),
            "oom_killed": bool(state.get("OOMKilled")),
            "restart_count": item.get("RestartCount", 0),
            "image_id": item["Image"],
            "config_image": config["Image"],
            "memory_bytes": host.get("Memory"),
            "memswap_bytes": host.get("MemorySwap"),
            "nano_cpus": host.get("NanoCpus"),
            "cgroup_parent": host.get("CgroupParent") or "",
            "port_bindings": sorted((port, b.get("HostIp"), b.get("HostPort"))
                                    for port, bindings in (host.get("PortBindings") or {}).items()
                                    for b in (bindings or [])),
        })
    return rows


def summarize_runtime(rows, image_ids):
    """Fail closed unless every official service runs its pinned image, not OOM killed and healthy."""
    services = {}
    for row in rows:
        require(row["state"] == "running", "service is not running")
        require(not row["oom_killed"], "service was OOM killed")
        require(row["health"] in ("none", "healthy"), "service health is not healthy")
        require(row["image_id"] == image_ids.get(row["config_image"]), "container image identity mismatch")
        require(row["service"] is not None, "unlabelled container")
        services[row["service"]] = {"container_id": row["container_id"], "image_id": row["image_id"],
                                    "health": row["health"], "memory_bytes": row["memory_bytes"],
                                    "memswap_bytes": row["memswap_bytes"]}
    require(set(services) == expected_services(), "runtime inventory differs from the official topology")
    return services


def wait_runtime(project, image_ids, seconds=HEALTH_SECONDS):
    deadline = time.monotonic() + seconds
    while True:
        rows = observe_runtime(project)
        settled = bool(rows) and all(r["state"] == "running" and r["health"] in ("none", "healthy") for r in rows)
        if settled or time.monotonic() >= deadline:
            return summarize_runtime(rows, image_ids)
        time.sleep(3)


def wait_ready(port, seconds=READY_SECONDS, diagnostics=None):
    """Poll the gateway. Each attempt records only its outcome class, never a response body."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        outcome = "unknown"
        try:
            client = app.Client(port, "console", READY_ATTEMPT_SECONDS)
            status, body, _ = client.request("GET", "/v1/health/version")
            outcome = str(status)
            if status == 200 and isinstance(body, dict) and body.get("version") == app.RELEASE:
                if diagnostics is not None:
                    diagnostics.append({"attempt": len(diagnostics) + 1, "outcome": outcome})
                return
        except (ValueError, OSError, http.client.HTTPException) as exc:
            outcome = type(exc).__name__
        if diagnostics is not None:
            diagnostics.append({"attempt": len(diagnostics) + 1, "outcome": outcome})
        time.sleep(2)
    raise ValueError("official API readiness deadline exceeded")


# ---- provisioning ---------------------------------------------------------------------------

def _private_json(path, payload):
    with fixtures.private_file(path) as fp:
        json.dump(payload, fp, indent=2, allow_nan=False)


def _write_overlay(path, text):
    with fixtures.private_file(path) as fp:
        fp.write(text)


def _snapshot(project):
    """Sanitized container facts for a failed run: states, health, restarts and OOM flags only."""
    try:
        return [{k: r[k] for k in ("service", "state", "health", "restart_count", "oom_killed")}
                for r in observe_runtime(project)]
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return {"snapshot_failed": type(exc).__name__}


def provision(args):
    project = args.project
    run_dir = Path(args.run_dir)
    receipt = {"kind": "LOCAL_APPWRITE_PROVISIONING", "status": "INCOMPLETE", "ranked_ready": False,
               "profile": PROFILE, "release": app.RELEASE, "database": "postgresql",
               "topology": "official combined", "project": project}
    base = compose = None
    stage = "local admission"
    start = time.monotonic()
    try:
        check_admission(profile=args.profile, project=project, objects=project_objects(project),
                        running=running_other_projects(project), busy_ports=busy_ports())
        os.mkdir(run_dir, 0o700)
        folder = run_dir / "appwrite"
        os.mkdir(folder, 0o700)
        stage = "official installer generate"
        official.cmd(installer_args(folder=folder, uid=os.getuid(), gid=os.getgid(),
                                    docker_gid=_docker_gid(), installer_ref=installer_ref(),
                                    project=project), timeout=300)
        stage = "verify generated outputs"
        receipt["generated_files"] = verify_outputs(folder)
        stage = "restrict MQTT host publications"
        receipt["mqtt_bindings"] = official.bind_mqtt_loopback(folder)
        base = DOCKER + ["compose", "-p", project, "--env-file", str(folder / ".env"),
                         "-f", str(folder / "docker-compose.yml")]
        stage = "validate official generated compose"
        generated = json.loads(official.cmd(base + ["config", "--format", "json"], timeout=120, cwd=folder))
        receipt["compose_checks"] = check_generated_model(generated)
        image_names = {name: svc["image"] for name, svc in generated["services"].items()}
        stage = "pin admitted digests and interim limits"
        _write_overlay(run_dir / "image.override.yml", image_overlay(image_names))
        _write_overlay(run_dir / "limits.override.yml", limits_overlay())
        compose = base + ["-f", str(run_dir / "image.override.yml"), "-f", str(run_dir / "limits.override.yml")]
        pinned = json.loads(official.cmd(compose + ["config", "--format", "json"], timeout=120, cwd=folder))
        receipt["pinned_checks"] = check_pinned_model(pinned)
        stage = "pull pinned images"
        official.cmd(compose + ["pull", "--quiet"], timeout=PULL_SECONDS, cwd=folder)
        image_ids = local_image_ids(sorted({pinned_ref(r) for r in requested_images().values()}))
        stage = "start official full topology"
        official.cmd(compose + ["up", "-d"], timeout=UP_SECONDS, cwd=folder)
        stage = "API readiness"
        receipt["readiness"] = []
        wait_ready(GATEWAY_PORT, diagnostics=receipt["readiness"])
        stage = "runtime health"
        receipt["runtime_before"] = wait_runtime(project, image_ids)
        stage = "console project and scoped setup key"
        secret = official.bootstrap(port=GATEWAY_PORT, project_id=project)
        _private_json(run_dir / "setup-key.local.json", {"key": secret})
        stage = "verify canonical medium fixture"
        manifest = dataset.verify(args.fixture)
        receipt["fixture"] = {"rows": manifest["total_rows"], "seed": manifest["seed"], "profile": manifest["profile"]}
        stage = "native medium seed"
        receipt["seed"] = {}
        app.seed(app.Client(GATEWAY_PORT, project, args.setup_seconds), manifest, secret, receipt["seed"],
                 medium_seed_only=True, admit_medium=medium_admission(args.profile),
                 credentials_path=str(run_dir / "users.local.json"))
        stage = "runtime after seed"
        receipt["runtime_after"] = wait_runtime(project, image_ids)
        require(receipt["runtime_after"].keys() == receipt["runtime_before"].keys()
                and all(receipt["runtime_after"][k]["container_id"] == receipt["runtime_before"][k]["container_id"]
                        and receipt["runtime_after"][k]["image_id"] == receipt["runtime_before"][k]["image_id"]
                        for k in receipt["runtime_before"]), "runtime membership changed")
        receipt["status"] = "DIAGNOSTIC_PASS"
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, http.client.HTTPException) as exc:
        receipt["failed_stage"] = stage
        receipt["failure_class"] = type(exc).__name__
        if type(exc) is ValueError and str(exc) in ALLOWED_REASONS:
            receipt["failure_reason"] = str(exc)
        if compose is not None:
            receipt["runtime_snapshot"] = _snapshot(project)
    finally:
        if compose is not None:
            try:
                official.cmd(compose + ["stop"], timeout=STOP_SECONDS, cwd=run_dir / "appwrite")
                receipt["stop"] = "PASS"
            except (ValueError, OSError, subprocess.SubprocessError):
                receipt["stop"] = "FAIL"
        receipt["elapsed_seconds"] = round(time.monotonic() - start, 3)
        if run_dir.is_dir():
            _private_json(run_dir / "receipt.json", receipt)
        print(json.dumps({k: receipt[k] for k in ("status", "failed_stage", "failure_class") if k in receipt}, indent=2))
    return 0 if receipt["status"] == "DIAGNOSTIC_PASS" else 2


def _docker_gid():
    import grp
    return grp.getgrnam(DOCKER_GROUP).gr_gid


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("provision", help="official topology, pins, interim limits and medium seed")
    run.add_argument("--profile", required=True, choices=(PROFILE,))
    run.add_argument("--fixture", required=True, help="canonical medium fixture directory (verified read-only)")
    run.add_argument("--run-dir", required=True, help="new private directory for this run")
    run.add_argument("--project", default=PROJECT, help="fresh benchmark project (rbbench-*), never reused")
    run.add_argument("--setup-seconds", type=int, default=SETUP_MAX)
    run.add_argument("--confirm-disposable", action="store_true")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    require(SETUP_MIN <= args.setup_seconds <= SETUP_MAX, "setup window outside 600..3600 seconds")
    require(args.confirm_disposable, "disposable confirmation required")
    require(re.fullmatch(PROJECT_PATTERN, args.project) is not None, "dedicated rbbench project required")
    return provision(args)


if __name__ == "__main__":
    raise SystemExit(main())
