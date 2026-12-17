#!/usr/bin/env python3
"""Remote lifecycle for one LOCAL_BARE_METAL_LAN platform at a time (the adapter behind local_lan_sequence).

Start renders and checks the LAN override on the SUT, then runs `compose up -d` with it; a unit start is
the owner-approved control prefix. Stop is `compose stop` or a unit stop. Nothing here runs `down`, `rm` or
`-v`, so volumes and native depots are kept. Privileged systemd control is exactly OWNER_CONTROL, the one
sudoers rule the owner installs; preflight refuses any other prefix and this module never adds sudo itself.

`preflight` refuses to run unless every platform has a configuration, a fixture verifier and an
expected runtime identity, so the campaign cannot start with an unverified fixture.
"""

import json
import socket
import time

import local_lan_campaign as camp
import local_lan_profile as lp
import local_lan_start as ls

SLICE = lp.SLICE
CGROUP_ROOT = "/sys/fs/cgroup"
SLICE_FILES = (("cpu.max", "500000 100000"), ("memory.max", "6442450944"), ("memory.swap.max", "0"))
FORBIDDEN_PORTS = (5432, 6379, 8123, 9000, 9009)
KINDS = ("compose", "unit")
CONNECT_TIMEOUT_SECONDS = 2
READY_TIMEOUT_SECONDS = 180
READY_POLL_SECONDS = 2
STOPPED_UNIT_STATES = ("inactive", "failed")
# The only privileged command: the owner's sudoers drop-in allows exactly start and stop of the TrailBase unit.
OWNER_CONTROL = ["sudo", "-n", "/usr/bin/systemctl"]
# The only native unit the owner may start or stop, by platform: the unit the sudoers drop-in names.
OWNER_UNITS = {"trailbase": "rbbench-trailbase-lan.service"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _can_connect(host, port):
    try:
        with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


class LanLifecycle:
    """`specs[platform]` describes one platform:
    compose kind: "compose" (argv prefix with -p/-f/--env-file), "project", "image_ids", "service_count";
    unit kind: "unit", "control" (argv prefix for systemctl, may be empty), "binary", "binary_sha256".
    Both kinds: "port" (the approved LAN port) and "verify" (a callable(platform) for fixture and integrity).
    """

    def __init__(self, specs, *, lan_ip, remote, connect=None):
        preflight(specs)  # an unverified platform refuses before any SUT command is possible
        self.specs = specs
        self.lan_ip = lp.private_lan_address(lan_ip)
        self.remote = remote
        self.connect = connect or _can_connect

    # --- start / stop: never down, never -v -------------------------------------------------
    def stop(self, platform):
        spec = self.specs[platform]
        if spec["kind"] == "compose":
            self.remote(spec["compose"] + ["stop"])
        else:
            self.remote(spec["control"] + ["stop", spec["unit"]])
        self.verify_stopped(platform)

    def verify_stopped(self, platform):
        """Proof the platform is down: no running container for its project, or an inactive unit."""
        spec = self.specs[platform]
        if spec["kind"] == "compose":
            running = self.remote(["docker", "ps", "-q", "--filter",
                                   f"label=com.docker.compose.project={spec['project']}"]).split()
            _require(not running, f"{len(running)} containers still running for {platform}")
        else:
            state = self.remote(["systemctl", "show", spec["unit"], "--property=ActiveState", "--value"]).strip()
            _require(state in STOPPED_UNIT_STATES, f"{platform} unit is '{state}', not stopped")

    def start(self, platform):
        spec = self.specs[platform]
        if spec["kind"] == "compose":
            self._start_compose(spec)
        else:
            self.remote(spec["control"] + ["start", spec["unit"]])

    def _start_compose(self, spec):
        """Render the LAN override on the SUT and check the merged model before `up -d` can run."""
        summary = json.loads(self.remote(ls.render_argv(spec, self.lan_ip, spec["port"])))
        ls.check_effective(summary, lan_address=self.lan_ip, endpoint_port=spec["port"],
                           expected_services=spec["service_count"])
        self.remote(ls.start_argv(spec, spec["lan_override"]["path"]))

    def wait_ready(self, platform, *, timeout=READY_TIMEOUT_SECONDS, poll=READY_POLL_SECONDS,
                   sleep=time.sleep, clock=time.monotonic):
        """Bounded wait for the approved endpoint to accept connections, so no fixture read races the start."""
        port = self.specs[platform]["port"]
        deadline = clock() + timeout
        while not self.connect(self.lan_ip, port):
            _require(clock() < deadline, f"{platform} endpoint did not accept connections within {timeout} s")
            sleep(poll)

    def verify_bindings(self, platform):
        """Runtime proof of the endpoint: running containers, or the native listener, sit on the LAN address only."""
        spec = self.specs[platform]
        if spec["kind"] == "compose":
            ids = self._container_ids(spec)
            lines = self.remote(["docker", "inspect", "-f", "{{json .NetworkSettings.Ports}}", *ids]).splitlines()
            ls.check_runtime_bindings([json.loads(line) for line in lines if line.strip()],
                                      lan_address=self.lan_ip, endpoint_port=spec["port"])
        else:
            ls.check_native_listener(self.remote(["ss", "-ltnH"]), lan_address=self.lan_ip,
                                     endpoint_port=spec["port"])

    # --- read-only verification ---------------------------------------------------------------
    def verify_slice(self):
        for name, expected in SLICE_FILES:
            value = self.remote(["cat", f"{CGROUP_ROOT}/{SLICE}/{name}"]).strip()
            _require(value == expected, f"{name} is '{value}', expected '{expected}'")

    def verify_identity(self, platform):
        spec = self.specs[platform]
        if spec["kind"] == "compose":
            ids = self._container_ids(spec)
            _require(len(ids) == spec["service_count"], f"{len(ids)} containers, expected {spec['service_count']}")
            images = self.remote(["docker", "inspect", "-f", "{{.Image}}", *ids]).split()
            unexpected = sorted(set(images) - set(spec["image_ids"]))
            _require(not unexpected, f"containers run unexpected image ids: {len(unexpected)}")
        else:
            digest = self.remote(["sha256sum", spec["binary"]]).split()[0]
            _require(digest == spec["binary_sha256"], "native binary digest does not match the pinned identity")

    def native_pid(self, platform):
        """The running MainPID of a native unit, read now, never from configuration."""
        spec = self.specs[platform]
        _require(spec["kind"] == "unit", f"{platform} is not a native unit")
        pid = self.remote(["systemctl", "show", spec["unit"], "--property=MainPID", "--value"]).strip()
        _require(pid.isdigit() and int(pid) > 1, f"{platform} unit has no running process")
        return int(pid)

    def verify_placement(self, platform):
        """Membership is read from the running process's cgroup, not from the configured parent."""
        spec = self.specs[platform]
        if spec["kind"] == "compose":
            for container in self._container_ids(spec):
                pid = self.remote(["docker", "inspect", "-f", "{{.State.Pid}}", container]).strip()
                _require(pid.isdigit() and int(pid) > 1, "a container has no running process")
                _require(f"{SLICE}/" in self.remote(["cat", f"/proc/{pid}/cgroup"]),
                         "a container is outside the shared slice")
        else:
            pid = self.native_pid(platform)
            _require(f"{SLICE}/{spec['unit']}" in self.remote(["cat", f"/proc/{pid}/cgroup"]),
                     "native process is outside the shared slice")

    def contained(self, platform):
        """Per-platform containment from the Generator: this endpoint answers; others and databases do not.
        A platform that shares this endpoint's port (supabase and appwrite both use 18080) is not foreign."""
        spec = self.specs[platform]
        platform_problems = []
        shared = []
        if not self.connect(self.lan_ip, spec["port"]):
            platform_problems.append(f"approved port {spec['port']} not reachable")
        for other, other_spec in self.specs.items():
            if other == platform or other_spec["port"] == spec["port"]:
                continue
            if self.connect(self.lan_ip, other_spec["port"]):
                shared.append(f"{other} answers on {other_spec['port']} while {platform} is active")
        for port in FORBIDDEN_PORTS:
            if self.connect(self.lan_ip, port):
                shared.append(f"forbidden port {port} reachable")
        return {"platform": platform_problems, "shared": shared}

    def verify_fixture(self, platform):
        self._verifier(platform)(platform)

    def verify_integrity(self, platform):
        self._verifier(platform)(platform)

    def _verifier(self, platform):
        verify = self.specs[platform].get("verify")
        _require(callable(verify), f"no fixture verifier wired for {platform}")
        return verify

    def _container_ids(self, spec):
        ids = self.remote(["docker", "ps", "-q", "--no-trunc", "--filter",
                           f"label=com.docker.compose.project={spec['project']}"]).split()
        _require(ids, "no containers for this platform project")
        return ids


def preflight(specs, *, expected_platforms=None):
    """Refuse before touching the SUT unless every platform is fully specified and verifiable."""
    expected = tuple(expected_platforms or camp.PLATFORM_ORDER)
    _require(set(specs) == set(expected), "specs must describe every platform exactly once")
    for platform in expected:
        spec = specs[platform]
        _require(spec.get("kind") in KINDS, f"{platform}: kind must be compose or unit")
        _require(type(spec.get("port")) is int and 1024 <= spec["port"] <= 65535, f"{platform}: unprivileged port required")
        _require(callable(spec.get("verify")), f"{platform}: fixture verifier not wired; refusing to start")
        if spec["kind"] == "compose":
            _require(spec.get("project") and spec.get("image_ids") and spec.get("service_count"),
                     f"{platform}: compose identity incomplete")
            override = spec.get("lan_override")
            _require(isinstance(override, dict) and override.get("bench_dir") and override.get("path"),
                     f"{platform}: LAN override location missing")
        else:
            _require(spec.get("unit") and spec.get("binary") and spec.get("binary_sha256"),
                     f"{platform}: native identity incomplete")
            _require(spec.get("control") == OWNER_CONTROL,
                     f"{platform}: control must be the owner-approved sudo systemctl prefix")
            _require(spec.get("unit") == OWNER_UNITS.get(platform),
                     f"{platform}: unit must be the owner-approved unit")
    return True
