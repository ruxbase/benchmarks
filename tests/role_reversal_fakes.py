#!/usr/bin/env python3
"""Two fake benchmark hosts for behaviour tests of run_cycle.sh.

`ssh` runs every remote command for real, in a per-host HOME, with stand-ins for
the host tools. Nothing leaves the machine and no load exists: a "workload" is a
line in dispatch.log. Admission, slot claiming, reconcile and the gates are the
real modules. Faults are chosen by scenario.json.
"""
import gzip
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "diagnostics" / "role_reversal"
sys.path[:0] = [str(ROOT), str(HARNESS), str(ROOT / "tests")]

SUT_IP, GEN_IP, PUBLIC_IP = "10.0.0.2", "10.0.0.1", "203.0.113.9"
PROJECT = "rbbench-abcdef012345"
ROLES = {"sut-alias": "sut", "gen-alias": "generator"}
APP_IMAGE = "sha256:ad3fe46976bb1b843bd435688a402fc416ffd03c3610e9b7f76160805c6cf108"
PG_IMAGE = "sha256:ab49524d18df7200b74ac9a475e1db6297fc1eb57da4c214c63d10ecc4b754fa"
HOST_TOOLS = ("docker", "ss", "curl", "ip", "chronyc", "ping", "pgrep", "hostname", "sleep", "python3")
OPERATOR_TOOLS = ("ssh", "curl", "sleep", "python3")
FAKE_SCRIPTS = ("host_admission.py", "fixture_scan.py", "mint_user_token.py", "reversal_capture.py",
                "network_counters.py", "sample_host.py", "reversal_trial.py", "server_log.py",
                "analyze.py", "reversal_gate.py")


def fake_root():
    return Path(os.environ["FAKE_ROOT"])


def scenario():
    path = fake_root() / "scenario.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def fault(name, purpose=None):
    """True when the scenario asks for `name`, for this run if it names one."""
    value = scenario().get(name)
    return value is not None and (purpose is None or value in (True, purpose))


def option(args, name):
    return args[args.index(name) + 1]


def write(path, value):
    Path(path).write_text(value if isinstance(value, str) else json.dumps(value) + "\n")


# --- world -----------------------------------------------------------------

def _stub(folder, tool):
    path = folder / tool
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).resolve()}" {tool} "$@"\n')
    path.chmod(0o700)


def build_world(root, link_receipts):
    """Create both hosts' files. `link_receipts` is (failed target, failed probe)."""
    import test_exploratory_trial as t
    import test_exploratory_resources as xr
    root = Path(root)
    target, probe = link_receipts
    for role in ("sut", "generator"):
        rb = root / role / "rb-exec"
        for name in ("deployment-20261216", "resource-plan-20261216", "trial-inputs", "seed-out",
                     "role-reversal"):
            (rb / name).mkdir(parents=True)
        (root / role / "rb-data" / "medium").mkdir(parents=True)
        (rb / "role-reversal" / "checkout").symlink_to(ROOT)
        xr.write_json(rb / "trial-inputs" / "link-sut.json", target, indent=None)
        xr.write_json(rb / "trial-inputs" / "link-generator.json", probe, indent=None)
        xr.write_json(rb / "trial-inputs" / "hist-sut.json", t.historical_host("sut"), indent=2)
        xr.write_json(rb / "trial-inputs" / "hist-generator.json", t.historical_host("generator"), indent=2)
        write(rb / "role-reversal" / "envelope.json",
              {"schema": 1, "platform": "ruxbase", "cpu": 5, "memory_bytes": 6442450944, "swap_bytes": 0})
        write(rb / "admin.env", "BENCH_ADMIN_EMAIL=a@example.invalid\n")
        stubs = root / role / "stubs"
        stubs.mkdir()
        for tool in HOST_TOOLS:
            _stub(stubs, tool)
    operator = root / "operator"
    operator.mkdir()
    for tool in OPERATOR_TOOLS:
        _stub(operator, tool)
    return root


def host_env(role):
    root = fake_root()
    return {"HOME": str(root / role), "PATH": f"{root / role / 'stubs'}:/usr/bin:/bin:/usr/sbin:/sbin",
            "FAKE_ROOT": str(root), "FAKE_ROLE": role}


# --- host tools ------------------------------------------------------------

def tool_ssh(args):
    index = 0
    while args[index].startswith("-"):
        index += 2 if args[index] == "-o" else 1
    role = ROLES[args[index]]
    env = host_env(role)
    command = " ".join(args[index + 1:])
    # As OpenSSH does: an interrupt or quit reaches this client, not the remote command, and it exits 255.
    # A signal the shell had already ignored (a background job) stays ignored.
    for signum in (signal.SIGINT, signal.SIGQUIT):
        if signal.getsignal(signum) != signal.SIG_IGN:
            signal.signal(signum, lambda *_: os._exit(255))
    capturing = "host_admission.py capture" in command
    if capturing and scenario().get("ssh_never_connects_capture") == role:
        return 255
    code = subprocess.run(["bash", "-c", command], env=env, cwd=env["HOME"], start_new_session=True).returncode
    if capturing and scenario().get("ssh_drops_capture") == role:
        return 255
    lost = scenario().get("copy_fail")
    # A transfer that reports failure although bytes arrived.
    return 255 if lost and command.startswith("cat ") and command.endswith("/" + lost) else code


def tool_sleep(args):
    # Keeps the script's bounded wait loops long enough when scenarios run side by side.
    time.sleep(0.05)
    return 0


def tool_hostname(args):
    print(os.environ.get("FAKE_ROLE", "operator"))
    return 0


def tool_docker(args):
    if args[0] == "inspect":
        image = "sha256:" + "0" * 64 if fault("wrong_image") else APP_IMAGE
        print(image)
        print(PG_IMAGE)
    elif args[0] == "compose":
        print("ok")
    elif args[0] == "ps" and fault("docker_ps_fails", os.environ["FAKE_ROLE"]):
        return 1
    return 0


def tool_ss(args):
    role = os.environ["FAKE_ROLE"]
    listeners = []
    if role == "sut":
        listeners = [f"{SUT_IP}:18090"] + (["0.0.0.0:5432"] if fault("extra_listener") else [])
    elif fault("generator_serving"):
        listeners = [f"{GEN_IP}:18090"]
    for address in listeners:
        print(f"LISTEN 0 4096 {address} 0.0.0.0:*")
    return 0


def tool_ip(args):
    address = "198.51.100.1" if fault("wrong_public_ip") else PUBLIC_IP
    print(f"2: eth0    inet {address}/24 brd 203.0.113.255 scope global eth0")
    return 0


def tool_curl(args):
    url = next(a for a in args if a.startswith("http"))
    if PUBLIC_IP in url:
        # An unreachable proxy looks like a refused connection.
        if os.environ.get("http_proxy") and "--noproxy" not in args:
            return 7
        if fault("public_reachable", os.environ.get("FAKE_ROLE", "operator")):
            return 0
        return 6 if fault("public_curl_error") else 28
    if "-w" in args:
        sys.stdout.write("200")
    return 0


def tool_pgrep(args):
    if fault("leftover") and any("pencode" in a for a in args):
        print("123 /home/admin/.opencode/opencode serve --service")
        return 0
    return 1


def _call_number(name):
    path = fake_root() / f"calls-{name}"
    count = int(path.read_text()) + 1 if path.is_file() else 1
    path.write_text(str(count))
    return count


def tool_chronyc(args):
    role = os.environ["FAKE_ROLE"]
    kind = scenario().get(f"clock_{role}")
    if kind and _call_number(f"chronyc-{role}") < scenario().get("clock_from_call", 1):
        kind = None
    fields = ["1F37EDB6", "ntp.example.invalid", "3", "1797400000.000000000", "0.000191",
              "0.000010", "0.000020", "1.2", "0.001", "0.01", "0.011979", "0.000908", "64.2", "Normal"]
    if kind == "fail":
        print("506 Cannot talk to daemon")
        return 1
    if kind == "command_missing":
        return 127
    if kind == "empty":
        return 0
    if kind == "malformed":
        print("Reference ID,unexpected")
        return 0
    if kind == "unsynchronised":
        fields[2], fields[13] = "0", "Not synchronised"
    if kind == "large_offset":
        fields[4] = "0.030000"
    if kind == "not_finite":
        fields[11] = "nan"
    if "-c" in args:
        print(",".join(fields))
    elif kind is None:
        print(f"System time     : {fields[4]} seconds fast of NTP time\n"
              f"Root delay      : {fields[10]} seconds\nRoot dispersion : {fields[11]} seconds")
    return 0


def tool_ping(args):
    import test_exploratory_trial as t
    target = args[-1]
    if fault("ping_fail"):
        print("50 packets transmitted, 0 received, 100% packet loss, time 9999ms")
        return 1
    first = -60000 if fault("ping_outside_window") else 100
    for i in range(50):
        stamp = (t.WINDOW_START + first + i * 200) / 1000
        print(f"[{stamp:.6f}] 64 bytes from {target}: icmp_seq={i + 1} ttl=64 time=0.500 ms")
    print("50 packets transmitted, 50 received, 0% packet loss, time 9999ms")
    return 0


def tool_python3(args):
    name = Path(args[0]).name if args else ""
    if name not in FAKE_SCRIPTS:
        os.execv(sys.executable, [sys.executable, *args])
    return globals()["script_" + name[:-3]](args[1:], args[0])


# --- host scripts ----------------------------------------------------------

# What a faulty host capture observes; the official code still judges and writes it.
CAPTURE_OVERRIDES = {
    "extra_issue": {"available_bytes_min": 0},
    "below_floor": {"effective_cpus": 4},
    "passes_capacity": {"effective_cpus": 8, "memory_bytes": 24 * 1024 ** 3},
    "wrong_commit": {"source_commit": "8" * 40},
}


def _observed_host(role, nonce):
    """Only the measurements are simulated, as host_admission.collect would return them."""
    import host_admission as h
    import test_role_reversal as base
    kind = scenario().get(f"capture_{role}")
    if kind == "hold":
        write(fake_root() / f"capturing-{role}", "")
        time.sleep(3)
    if kind == "no_receipt":
        raise ValueError("simulated observation failure")
    if kind == "incomplete":
        return {"schema": 1, "kind": "HOST_PREFLIGHT", "role": role, "nonce": nonce,
                "status": "INCOMPLETE", "ranked_ready": False, "failure_class": "OSError"}
    session = "cd" * 16 if kind == "other_session" else nonce
    machine = base.SUT_MACHINE if role == "sut" else base.GEN_MACHINE
    machine = "9" * 32 if kind == "other_machine" else machine
    now = int(time.time()) - (86400 if kind == "stale" else 0)
    row = base.host_row(role, now, **CAPTURE_OVERRIDES.get(kind, {}))
    row.update(nonce=session, machine_fingerprint=h.fingerprint("machine", session, machine),
               boot_fingerprint=h.fingerprint("boot", session, base.BOOT[role]))
    return row


def script_host_admission(args, path):
    """The official command line: its arguments, receipt files and exit codes are real."""
    import host_admission as h
    h.collect = lambda role, nonce, data_dir: _observed_host(role, nonce)
    sys.argv = [path, *args]
    code = h.main()
    if args[0] == "capture" and scenario().get(f"capture_{option(args, '--role')}") == "truncated":
        out = Path(option(args, "--out"))
        out.write_bytes(out.read_bytes()[:40])
    return code


def script_reversal_gate(args, path):
    """The real gates; only this host's identity is simulated."""
    import test_role_reversal as base
    import reversal_admission as a
    import reversal_gate as g
    commit = scenario().get("checkout_commit", base.COMMIT)
    a.current_identity = lambda: base.identity(os.environ["FAKE_ROLE"], commit=commit)
    return g.main(args)


def script_fixture_scan(args, path):
    import test_exploratory_trial as t
    phase = args[0]
    if fault(f"{phase}_scan_fail"):
        return 1
    build = t.valid_fixture_verification_pre if phase == "pre" else t.valid_fixture_verification_post
    ids = [args[i + 1] for i, a in enumerate(args) if a == "--trial-id"]
    for trial_id in ids:
        target = Path(option(args, "--out-dir")) / f"{phase}-{trial_id}.json"
        with open(target, "x") as handle:
            handle.write(json.dumps(build(t.medium_manifest(), trial_id=trial_id, project=PROJECT)))
    return 0


def script_mint_user_token(args, path):
    sys.stdout.write("fake-token")
    return 0


def script_reversal_capture(args, path):
    import test_exploratory_trial as t
    import test_role_reversal as base
    import reversal_admission as a
    import reversal_capture as c
    ns = c.build_parser().parse_args(args)
    purpose = Path(ns.out).parent.name
    a.current_identity = lambda: base.identity("sut")
    binding = a.bind_session(ns, "sut")
    session = a.resource_session(binding, ns.trial_id, ns.local, ns.peer, ns.api_port)
    capture = t.valid_resource_capture(trial_id=ns.trial_id)
    if fault("capture_short", purpose):
        # Self-consistent, so only the window alignment can refuse it.
        capture["samples"] = capture["samples"][:28]
        capture["sampled_inventory"]["checks"] = len(capture["samples"]) + 1
    for phase in ("before", "after"):
        capture[phase]["session"] = dict(session)
    write(ns.before_out, capture["before"])
    print("SUT sampler ready; run the single generator trial now.", flush=True)
    if fault("capture_missing", purpose):
        return 0
    if fault("capture_fail", purpose):
        write(ns.out, {"kind": "REMOTE_SUT_CAPTURE", "status": "INCOMPLETE", "ranked_ready": False})
        return 2
    if fault("capture_invalid", purpose):
        capture["after"]["session"] = {**session, "trial_id": "0" * 32}
    write(ns.out, capture)
    return 0


def script_network_counters(args, path):
    import test_exploratory_trial as t
    host = option(args, "--host")
    out = Path(option(args, "--out"))
    if fault(f"net_fail_{host}", out.parent.name):
        return 2
    rows = [row for row in t.valid_network_rows() if row["host"] == host]
    for row in rows:
        row.update(trial_id=option(args, "--trial-id"), private_ip=option(args, "--private-ip"))
    if fault("net_short", out.parent.name):
        rows = [row for row in rows if row["timestamp_ms"] <= t.WINDOW_START + 3000]
    write(out, "".join(json.dumps(row) + "\n" for row in rows))
    return 0


def script_sample_host(args, path):
    import test_exploratory_trial as t
    out = Path(option(args, "--out"))
    host = "sut" if "--pg-container" in args else "generator"
    purpose = out.parent.name
    if fault("hold_observers", purpose):
        time.sleep(8)  # The real samplers outlast the workload.
    if fault(f"sample_fail_{host}", purpose):
        return 1
    if fault(f"sample_missing_{host}", purpose):
        return 0
    last = 4000 if fault(f"sample_short_{host}", purpose) else 20000
    rows = [{"wall_ms": t.WINDOW_START - 5000 + offset} for offset in range(0, 5000 + last, 250)]
    rows.append({"sampler_cpu_seconds": 0.1, "seconds": 40})
    write(out, "".join(json.dumps(row) + "\n" for row in rows))
    if "--pg-container" in args:
        lines = [f"db|{t.WINDOW_START + offset}|6|1|1|1|1" for offset in range(-5000, 20000, 250)]
        if fault("pg_error", purpose):
            lines.append('psql: error: connection to server failed')
        write(str(out) + ".pg", "\n".join(lines) + "\n")
    return 0


def _trial_row(ns, binding, purpose):
    import test_exploratory_trial as t
    dropped = 5 if fault("drops", purpose) else 0
    invalid = 2 if fault("invalid", purpose) else 0
    trial = {"trial": 1, "status": "FAIL" if dropped or invalid else "DIAGNOSTIC_PASS",
             "exit_code": 99 if dropped or invalid else 0, "private_route_rechecked": True,
             "private_post_checks": 3, "measurement_window": t.WINDOW,
             "counts": {"valid": 1000 - dropped - invalid, "invalid": invalid, "dropped": dropped},
             "latency_ms": {"p(95)": 1.0}}
    if fault("evidence_invalid", purpose):
        trial.update(status="INVALID_EVIDENCE", failure_stage="PRIVATE_ROUTE_AFTER",
                     failure_class="ValueError")
    if fault("unexplained_exit", purpose):
        trial.update(status="FAIL", exit_code=107)
    if fault("nothing_completed", purpose):
        trial.update(status="FAIL", exit_code=99, counts={"valid": 0, "invalid": 0, "dropped": 1000})
    if fault("summary_missing", purpose):
        trial = {"trial": 1, "status": "FAIL", "exit_code": 107, "private_route_rechecked": True,
                 "failure_stage": "SUMMARY_MISSING"}
    status = "DIAGNOSTIC_PASS" if trial["status"] == "DIAGNOSTIC_PASS" else "FAIL"
    return {"kind": "PRIVATE_REMOTE_READ_DIAGNOSTIC", "status": status, "ranked_ready": False,
            "platform": ns.platform, "mode": ns.mode, "rate": ns.rate, "seconds": 10, "repeat": 1,
            "remote_transport": binding, "trials": [trial]}


def script_reversal_trial(args, path):
    import link_admission as link
    import exploratory_trial as x
    import test_exploratory_trial as t
    import test_role_reversal as base
    import reversal_admission as a
    import reversal_trial as tr
    if args[0] != "run":
        return tr.main(args)
    ns = tr.build_parser().parse_args(args)
    state = {"clean": True}
    a.current_identity = lambda: base.identity("generator", clean=state["clean"])
    link.route = lambda *_: None
    x.load_fixture = lambda _: t.medium_manifest()
    tr.shutil.which = lambda _: "/bin/k6"

    def workload(read_bench, preallocated):
        def run(platform, origin, *ignored, output=None, remote_admission=None, **kwargs):
            binding = remote_admission.validate(origin)
            with open(fake_root() / "dispatch.log", "a") as log:
                log.write(f"{ns.cycle} {ns.purpose}\n")
            out = Path(output)
            out.mkdir(mode=0o700)
            row = _trial_row(ns, binding, ns.purpose)
            if not fault("receipt_missing", ns.purpose):
                write(out / "receipt.json", row)
            if not fault("summary_missing", ns.purpose):
                write(out / "trial-1.json", {"scenario_start_ms": t.WINDOW_START})
            write(out / "plan.json", {"records": [{"path": "/api/collections/bench_posts/records/p"}]})
            with gzip.open(out / "k6-samples.json.gz", "wt") as handle:
                handle.write("")
            if fault("hold_workload", ns.purpose):
                time.sleep(2)
            if fault("final_admission", ns.purpose):
                state["clean"] = False
            return 0 if row["status"] == "DIAGNOSTIC_PASS" else 1
        return run

    tr.vu_workload = workload
    return tr.main(args)


def script_server_log(args, path):
    if fault("server_log_fail"):
        return 1
    write(option(args, "--out"), '{"end_ms": 1700000000100, "status": 200, "exec_ms": 1, "path": "/p"}\n')
    return 0


def script_analyze(args, path):
    print(json.dumps({"summary": {}, "joined_requests": 0}))
    return 0


def main():
    tool, args = sys.argv[1], sys.argv[2:]
    return globals()["tool_" + tool](args)


if __name__ == "__main__":
    raise SystemExit(main())
