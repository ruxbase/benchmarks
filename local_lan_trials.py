#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN trials: one campaign row per trial, over the owner-approved LAN origin.

Auth and realtime rows are NOT_RUN_HARNESS_PENDING and never run. Every other planned row runs
one warm-up and one measured trial against the SUT LAN address. Platforms run one at a time
(local_lan_sequence): each is started alone, proven contained, measured, and stopped. Nothing is
published or run unless the caller confirms the owner's firewall apply, and preflight refuses
before any SUT command when a fixture verifier or runtime identity is missing.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import dataset
import local_lan_campaign as camp
import local_lan_lifecycle as lc
import local_lan_rehearsal as lr
import local_lan_runner as rn
import local_lan_sequence as seq
import local_lan_verify as lv
import read_bench as rb
from local_lan_profile import private_lan_address

HARNESS_MODES = frozenset({"auth", "realtime"})
ORIGIN_KIND = "LAN"
ACTIVE_MODE_WRITE_PERCENT = 20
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
    workload["private_remote"] = True  # same flag read_bench.run sets for remote origins
    return workload


def phase_directory(root, stamp, platform, mode, phase):
    """Private run folder for this stamp (created once), then the phase's own trial directory (not created)."""
    run_dir = Path(root) / f"lan-{stamp}"
    run_dir.mkdir(mode=0o700, exist_ok=True)
    return run_dir / f"{platform}-{mode}-{phase}"


def _platform_args(platform, settings, host):
    """Credential-fetch arguments. The SUT endpoint host is the LAN address, so tokens come from the bound endpoint."""
    return argparse.Namespace(platform=platform, users_file=settings["users_file"],
                              user_email=settings.get("user_email", lr.DEFAULT_USER_EMAIL),
                              env_file=settings.get("env_file"), project=settings.get("project"), host=host)


def _run_phase(row, *, config, lifecycle, phase, seconds, manifest, credentials, stamp):
    """One k6 trial with both samplers. The phase name keeps warm-up and measured evidence apart.
    A native platform's process is resolved now, and its trial must carry process evidence."""
    platform, mode = row["platform"], row["mode"]
    settings = config["platforms"][platform]
    native = lifecycle is not None and lifecycle.specs[platform]["kind"] == "unit"
    workload = build_lan_workload(platform, config["lan_ip"], lr.SUT_PORTS[platform], manifest, mode,
                                  row["rate"], seconds, approved_ports=config["approved_ports"])
    samplers = lr.rehearsal_samplers(lr.run_local, lr.remote_shell_runner(config["control_path"], config["ssh_target"]),
                                     project=settings.get("project"),
                                     native_pid=lifecycle.native_pid(platform) if native else None)
    out = phase_directory(config["out_root"], stamp, platform, mode, phase)
    receipt = rn.execute_trial(
        workload=workload, out_dir=out, env=dict(os.environ, **credentials), samplers=samplers, seconds=seconds,
        min_samples=lr.MIN_SAMPLES, trial_label=f"lan-{platform}-{mode}-{phase}", k6_path=config.get("k6"),
        native_required=native)
    return receipt["status"]


def _run_trial(row, *, config, stamp, lifecycle=None):
    """Warm-up, then the measured trial, for one planned row. Stops at the first failed phase."""
    settings = config["platforms"][row["platform"]]
    manifest = dataset.verify(config["dataset"])
    remote = lr.remote_argv_runner(config["control_path"], config["ssh_target"])
    credentials = lr.platform_env(_platform_args(row["platform"], settings, config["lan_ip"]), remote)
    status = None
    for phase, seconds in (("warmup", row["warm_up_seconds"]), ("measured", row["seconds"])):
        status = _run_phase(row, config=config, lifecycle=lifecycle, phase=phase, seconds=seconds,
                            manifest=manifest, credentials=credentials, stamp=stamp)
        if status != camp.DIAGNOSTIC_STATUS:
            break
    return status


def make_trial_runner(config, *, stamp, run_trial=None, lifecycle=None):
    """Return runner(row) for campaign.execute. Harness rows return without touching the SUT."""
    trial = run_trial or _run_trial

    def runner(row):
        if row["mode"] in HARNESS_MODES:
            return camp.HARNESS_PENDING
        return trial(row, config=config, stamp=stamp, lifecycle=lifecycle)

    return runner


def run_campaign(config, *, stamp, confirm_lan_publish, lifecycle, runner=None):
    """Run the matrix one platform at a time. Refuses without owner confirmation before any SUT command."""
    _require(confirm_lan_publish is True, "LAN publish requires explicit owner confirmation")
    rows, outcomes = seq.run_sequence(lifecycle, runner or make_trial_runner(config, stamp=stamp, lifecycle=lifecycle))
    return rows, outcomes, seq.campaign_exit_code(outcomes, rows)


# Live fixture and integrity verifiers, one per platform, attached in code and never read from JSON.
# Each re-reads the platform through the LAN endpoint (local_lan_verify); no receipt satisfies a check.
FIXTURE_VERIFIERS = {platform: lv.verifier_for for platform in camp.PLATFORM_ORDER}


def sut_runner(config):
    """SUT argv runner with the verification timeout. Built per call, so no SSH runner exists before preflight."""
    return lambda argv, stdin=None: lr.remote_argv_runner(
        config["control_path"], config["ssh_target"], timeout=lv.SCAN_TIMEOUT_SECONDS)(argv, stdin)


def lifecycle_specs(config, remote):
    """Per-platform lifecycle specs with the live verifiers attached. Building them runs no SUT command."""
    _require(isinstance(config.get("lifecycle"), dict), "config missing lifecycle specs")
    for platform in camp.PLATFORM_ORDER:
        _require(platform in FIXTURE_VERIFIERS, f"{platform}: fixture verifier not wired; refusing to start")
    return {platform: dict(config["lifecycle"][platform],
                           verify=FIXTURE_VERIFIERS[platform](platform, config, remote))
            for platform in camp.PLATFORM_ORDER}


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
    specs = lifecycle_specs(config, sut_runner(config))
    lc.preflight(specs)  # refuses before any SUT command (the SSH runner below is built only after this passes)
    adapter = lc.LanLifecycle(specs, lan_ip=config["lan_ip"],
                              remote=lr.remote_argv_runner(config["control_path"], config["ssh_target"]))
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    rows, outcomes, code = run_campaign(config, stamp=stamp, confirm_lan_publish=args.confirm_lan_publish,
                                        lifecycle=adapter)
    _write_private(Path(config["out_root"]) / f"campaign-{stamp}.json", {"rows": rows, "outcomes": outcomes})
    print(json.dumps({"exit_code": code, "statuses": _summary(rows), "outcomes": outcomes}, sort_keys=True))
    return code


def cli(argv=None):
    """Exit 2 with the refusal message for a deliberate refusal, so no traceback reaches the operator."""
    try:
        return main(argv)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(cli())
