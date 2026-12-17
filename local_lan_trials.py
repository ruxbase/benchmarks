#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN trials: one campaign row per trial, over the owner-approved LAN origin.

Auth and realtime rows are NOT_RUN_HARNESS_PENDING and never run. Every other planned row
runs one warm-up and one measured trial against the SUT LAN address. Nothing is published
or run unless the caller confirms the owner's firewall apply, and the Generator confirms
containment (approved ports answer, database ports do not) first.
"""

import argparse
import json
import os
import socket
import time
from pathlib import Path

import dataset
import local_lan_campaign as camp
import local_lan_rehearsal as lr
import local_lan_runner as rn
import read_bench as rb
from local_lan_profile import private_lan_address

HARNESS_MODES = frozenset({"auth", "realtime"})
ORIGIN_KIND = "LAN"
ACTIVE_MODE_WRITE_PERCENT = 20
CONNECT_TIMEOUT_SECONDS = 2
FORBIDDEN_PORTS = (5432, 6379, 8123, 9000, 9009)
REQUIRED_CONFIG_KEYS = ("lan_ip", "approved_ports", "control_path", "ssh_target", "dataset", "out_root", "platforms")
MIN_UNPRIVILEGED_PORT = 1024
MAX_PORT = 65535


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def lan_origin(lan_ip, port):
    """Canonical origin on the SUT LAN address. The address must be private and not loopback."""
    return f"http://{private_lan_address(lan_ip)}:{port}"


def build_lan_workload(platform, lan_ip, port, manifest, mode, rate, seconds, *, approved_ports):
    """Read-bench plan for one LAN origin. Only owner-approved published ports are admitted."""
    _require(port in approved_ports, "published port is not on the approved list")
    origin = lan_origin(lan_ip, port)
    base = rb.plan(platform, rn.LOOPBACK_PLACEHOLDER, manifest, 0, rate, seconds)
    workload = rb.extend_plan(base, mode, ACTIVE_MODE_WRITE_PERCENT, 0)
    workload["origin"] = origin
    workload["origin_kind"] = ORIGIN_KIND
    workload["local_lan_profile"] = True
    return workload


def _can_connect(host, port):
    try:
        with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


def containment_problems(lan_ip, approved_ports, *, connect=None):
    """Generator-side check before any publish-dependent run. Returns a list; empty means contained."""
    connect = connect or _can_connect
    problems = [f"approved port {port} not reachable" for port in approved_ports if not connect(lan_ip, port)]
    problems += [f"forbidden port {port} reachable" for port in FORBIDDEN_PORTS if connect(lan_ip, port)]
    return problems


def _platform_args(platform, settings):
    return argparse.Namespace(platform=platform, users_file=settings["users_file"],
                              user_email=settings.get("user_email", lr.DEFAULT_USER_EMAIL),
                              env_file=settings.get("env_file"), project=settings.get("project"))


def _run_phase(row, *, config, phase, seconds, manifest, credentials, stamp):
    """One k6 trial with both samplers. The phase name keeps warm-up and measured evidence apart."""
    platform, mode = row["platform"], row["mode"]
    settings = config["platforms"][platform]
    workload = build_lan_workload(platform, config["lan_ip"], lr.SUT_PORTS[platform], manifest, mode,
                                  row["rate"], seconds, approved_ports=config["approved_ports"])
    samplers = lr.rehearsal_samplers(lr.run_local, lr.remote_shell_runner(config["control_path"], config["ssh_target"]),
                                     project=settings.get("project"), native_pid=settings.get("pid"))
    out = Path(config["out_root"]) / f"lan-{stamp}" / f"{platform}-{mode}-{phase}"
    receipt = rn.execute_trial(
        workload=workload, out_dir=out, env=dict(os.environ, **credentials), samplers=samplers, seconds=seconds,
        min_samples=lr.MIN_SAMPLES, trial_label=f"lan-{platform}-{mode}-{phase}", k6_path=config.get("k6"))
    return receipt["status"]


def _run_trial(row, *, config, stamp):
    """Warm-up, then the measured trial, for one planned row. Stops at the first failed phase."""
    settings = config["platforms"][row["platform"]]
    manifest = dataset.verify(config["dataset"])
    remote = lr.remote_argv_runner(config["control_path"], config["ssh_target"])
    credentials = lr.platform_env(_platform_args(row["platform"], settings), remote)
    status = None
    for phase, seconds in (("warmup", row["warm_up_seconds"]), ("measured", row["seconds"])):
        status = _run_phase(row, config=config, phase=phase, seconds=seconds, manifest=manifest,
                            credentials=credentials, stamp=stamp)
        if status != camp.DIAGNOSTIC_STATUS:
            break
    return status


def make_trial_runner(config, *, stamp, run_trial=None):
    """Return runner(row) for campaign.execute. Harness rows return without touching the SUT."""
    trial = run_trial or _run_trial

    def runner(row):
        if row["mode"] in HARNESS_MODES:
            return camp.HARNESS_PENDING
        return trial(row, config=config, stamp=stamp)

    return runner


def run_campaign(config, *, stamp, confirm_lan_publish, containment=None, runner=None):
    """Run the planned matrix over the LAN origin. Refuses without owner confirmation and containment."""
    _require(confirm_lan_publish is True, "LAN publish requires explicit owner confirmation")
    problems = (containment or containment_problems)(config["lan_ip"], config["approved_ports"])
    _require(not problems, "containment failed: " + "; ".join(problems))
    rows = camp.execute(runner or make_trial_runner(config, stamp=stamp))
    return rows, camp.exit_code_for(rows)


def load_config(path):
    """Read and validate the campaign configuration. The file lives outside the repository."""
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in REQUIRED_CONFIG_KEYS:
        _require(key in config, f"config missing {key}")
    private_lan_address(config["lan_ip"])
    ports = config["approved_ports"]
    _require(isinstance(ports, list) and all(
        type(port) is int and MIN_UNPRIVILEGED_PORT <= port <= MAX_PORT for port in ports),
        "approved_ports must be unprivileged integers")
    _require(set(config["platforms"]) == set(camp.PLATFORM_ORDER), "config must describe all four platforms")
    return config


def _write_private(path, payload):
    """Create a new file readable only by its owner (no default-permission window)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _summary(rows):
    counts = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="LOCAL_BARE_METAL_LAN campaign over the approved LAN origin")
    parser.add_argument("--config", required=True, help="campaign JSON outside the repository (mode 0600)")
    parser.add_argument("--confirm-lan-publish", action="store_true",
                        help="the owner has applied the firewall and authorized the LAN publish")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    rows, code = run_campaign(config, stamp=stamp, confirm_lan_publish=args.confirm_lan_publish)
    _write_private(Path(config["out_root"]) / f"campaign-{stamp}.json", rows)
    print(json.dumps({"exit_code": code, "statuses": _summary(rows)}, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
