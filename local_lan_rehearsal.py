#!/usr/bin/env python3
"""TUNNEL_REHEARSAL: the LAN execution path over an SSH forward to SUT loopback.

The forward maps a Mac loopback port to the SUT's 127.0.0.1:18090. It exercises the
real runner, k6 and samplers before any LAN exposure exists. Its receipts carry
origin_kind=TUNNEL_REHEARSAL and are never LAN measurements.
"""

import argparse
import ipaddress
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

import dataset
import local_lan_probes as pr
import read_bench as rb
from local_lan_runner import LOOPBACK_PLACEHOLDER, execute_trial
from local_lan_sampler import Sampler

REHEARSAL_KIND = "TUNNEL_REHEARSAL"
SUT_APP_PORT = 18090
MODES = ("read", "query", "mixed")
MAX_RATE = 5000
MIN_SECONDS = 5
MAX_SECONDS = 120
MIN_SAMPLES = 3
COMMAND_TIMEOUT_SECONDS = 60
DEFAULT_K6 = str(Path.home() / "rb-local" / "bin" / "k6")
DEFAULT_USER_EMAIL = "bench000@example.invalid"
MIN_TUNNEL_PORT = 1024
MAX_TUNNEL_PORT = 65535
SAMPLE_INTERVAL_SECONDS = 1.0
TOKEN_CHARS = frozenset(chr(code) for code in range(0x21, 0x7F))
TOKEN_MAX_LENGTH = 8192
DEFAULT_SUT_HOST = "127.0.0.1"  # the tunnel rehearsal: SUT loopback; LAN runs pass the SUT LAN address

# Runs on the SUT via stdin. It logs in one seeded ordinary user and prints only the token.
# Credentials are read from the mode-0600 seed output and never printed or written.
TOKEN_SCRIPT = """\
import json, sys, urllib.request
users_path, email, port = sys.argv[1], sys.argv[2], sys.argv[3]
host = sys.argv[4] if len(sys.argv) > 4 else "127.0.0.1"
with open(users_path, encoding="utf-8") as fp:
    users = json.load(fp)
matches = [(uid, entry) for uid, entry in users.items() if entry["email"] == email]
if len(matches) != 1:
    sys.exit("user not found")
uid, entry = matches[0]
body = json.dumps({"identity": email, "password": entry["password"]}).encode()
request = urllib.request.Request(
    f"http://{host}:{port}/api/collections/bench_users/auth-with-password",
    data=body, headers={"Content-Type": "application/json"}, method="POST")
try:
    with urllib.request.urlopen(request, timeout=10) as response:
        result = json.loads(response.read())
except Exception:
    sys.exit("authentication failed")
if result.get("record", {}).get("id") != uid:
    sys.exit("token identity mismatch")
sys.stdout.write(result["token"])
"""


def admit_rehearsal_origin(origin, tunnel_port):
    """Admit exactly the canonical Mac loopback tunnel origin on an unprivileged port."""
    if not isinstance(tunnel_port, int) or not MIN_TUNNEL_PORT <= tunnel_port <= MAX_TUNNEL_PORT:
        raise ValueError("tunnel port outside the unprivileged range")
    if origin != f"http://127.0.0.1:{tunnel_port}":
        raise ValueError("rehearsal origin must be the canonical loopback tunnel origin")
    return {"origin": origin, "port": tunnel_port, "kind": REHEARSAL_KIND}


def build_rehearsal_workload(platform, origin, manifest, mode, rate, seconds, *, tunnel_port,
                             write_percent=20, owner=0):
    """Build the read_bench plan for the tunnel origin, labelled as rehearsal."""
    admitted = admit_rehearsal_origin(origin, tunnel_port)
    base = rb.plan(platform, LOOPBACK_PLACEHOLDER, manifest, 0, rate, seconds)
    workload = rb.extend_plan(base, mode, write_percent, owner)
    workload["origin"] = admitted["origin"]
    workload["origin_kind"] = REHEARSAL_KIND
    workload["local_lan_profile"] = True
    return workload


def fetch_trailbase_env(run, *, users_file, user_email, port, host=DEFAULT_SUT_HOST):
    """TrailBase: native login for one seeded user. The auth token is the only value passed on."""
    argv = ["python3", "-", users_file, user_email, str(port), _sut_host(host)]
    token = single_value(run(argv, TRAILBASE_TOKEN_SCRIPT))
    return {"BENCH_USER_TOKEN": token}


def _sut_host(value):
    """The SUT-side endpoint address: an IPv4 literal only, never a name, URL or shell fragment."""
    return str(ipaddress.IPv4Address(value))


def single_value(output):
    value = output.strip()
    if not value or len(value) > TOKEN_MAX_LENGTH or not set(value) <= TOKEN_CHARS:
        raise ValueError("remote output is not a single value")
    return value


def fetch_user_token(run, *, users_file, user_email, port, host=DEFAULT_SUT_HOST):
    """Log in one seeded ordinary user on the SUT and return its token. Output must be one token."""
    argv = ["python3", "-", users_file, user_email, str(port), _sut_host(host)]
    return single_value(run(argv, TOKEN_SCRIPT))


def fetch_appwrite_env(run, *, users_file, user_email, port, project, host=DEFAULT_SUT_HOST):
    """Appwrite: session login then JWT for one seeded user. Returns the JWT and the benchmark project."""
    if not APPWRITE_PROJECT_PATTERN.fullmatch(project):
        raise ValueError("appwrite project must be a benchmark project name")
    argv = ["python3", "-", users_file, user_email, str(port), project, _sut_host(host)]
    token = single_value(run(argv, APPWRITE_TOKEN_SCRIPT))
    return {"BENCH_USER_TOKEN": token, "BENCH_APPWRITE_PROJECT": project}


def fetch_supabase_env(run, *, users_file, user_email, env_file, port, host=DEFAULT_SUT_HOST):
    """Supabase: GoTrue password login for one seeded user, plus the public anon key from the SUT env file."""
    argv = ["python3", "-", users_file, user_email, str(port), env_file, _sut_host(host)]
    token = single_value(run(argv, SUPABASE_TOKEN_SCRIPT))
    anon = single_value(run(["sed", "-n", "s/^ANON_KEY=//p", env_file], None))
    return {"BENCH_USER_TOKEN": token, "BENCH_SUPABASE_ANON_KEY": anon}


def rehearsal_samplers(run_mac, run_sut, project=None, native_pid=None):
    """Mac and SUT samplers for the trial. Names match the runner's aggregation keys."""
    return {
        "mac": Sampler(lambda: pr.mac_sample(run_mac), interval=SAMPLE_INTERVAL_SECONDS),
        "sut": Sampler(lambda: pr.sut_sample(run_sut, project=project, pid=native_pid), interval=SAMPLE_INTERVAL_SECONDS),
    }


SUPABASE_GATEWAY_PORT = 18080
TRAILBASE_PORT = 4000
APPWRITE_GATEWAY_PORT = 18080
APPWRITE_PROJECT_PATTERN = re.compile(r"rbbench-[a-z0-9][a-z0-9-]{2,24}")
SUT_PORTS = {"ruxbase": SUT_APP_PORT, "supabase": SUPABASE_GATEWAY_PORT, "trailbase": TRAILBASE_PORT,
             "appwrite": APPWRITE_GATEWAY_PORT}
TRAILBASE_TOKEN_SCRIPT = """\
import json, sys, urllib.request
users_path, email, port = sys.argv[1], sys.argv[2], sys.argv[3]
host = sys.argv[4] if len(sys.argv) > 4 else "127.0.0.1"
with open(users_path, encoding="utf-8") as fp:
    users = json.load(fp)
matches = [entry for entry in users.values() if entry["email"] == email]
if len(matches) != 1:
    sys.exit("user not found")
body = json.dumps({"email": email, "password": matches[0]["password"]}).encode()
request = urllib.request.Request(
    f"http://{host}:{port}/api/auth/v1/login",
    data=body, headers={"Content-Type": "application/json"}, method="POST")
try:
    with urllib.request.urlopen(request, timeout=10) as response:
        result = json.loads(response.read())
except Exception:
    sys.exit("authentication failed")
sys.stdout.write(result["auth_token"])
"""
SUPABASE_TOKEN_SCRIPT = """\
import json, sys, urllib.request
users_path, email, port, env_path = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
host = sys.argv[5] if len(sys.argv) > 5 else "127.0.0.1"
with open(users_path, encoding="utf-8") as fp:
    users = json.load(fp)
matches = [entry for entry in users.values() if entry["email"] == email]
if len(matches) != 1:
    sys.exit("user not found")
anon = [line.split("=", 1)[1].strip() for line in open(env_path, encoding="utf-8") if line.startswith("ANON_KEY=")]
if len(anon) != 1:
    sys.exit("anon key not found")
body = json.dumps({"email": email, "password": matches[0]["password"]}).encode()
request = urllib.request.Request(
    f"http://{host}:{port}/auth/v1/token?grant_type=password",
    data=body, headers={"apikey": anon[0], "Content-Type": "application/json"}, method="POST")
try:
    with urllib.request.urlopen(request, timeout=10) as response:
        result = json.loads(response.read())
except Exception:
    sys.exit("authentication failed")
sys.stdout.write(result["access_token"])
"""


APPWRITE_TOKEN_SCRIPT = """\
import json, sys, urllib.request
users_path, email, port, project = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
host = sys.argv[5] if len(sys.argv) > 5 else "127.0.0.1"
with open(users_path, encoding="utf-8") as fp:
    users = json.load(fp)
matches = [entry for entry in users.values() if entry["email"] == email]
if len(matches) != 1:
    sys.exit("user not found")
headers = {"Content-Type": "application/json", "X-Appwrite-Project": project, "Origin": "http://localhost"}
base = f"http://{host}:{port}"
body = json.dumps({"email": email, "password": matches[0]["password"]}).encode()
try:
    login = urllib.request.Request(base + "/v1/account/sessions/email", data=body, headers=headers, method="POST")
    with urllib.request.urlopen(login, timeout=10) as response:
        cookies = response.headers.get_all("Set-Cookie") or []
    from http.cookies import SimpleCookie
    jar = SimpleCookie()
    for value in cookies:
        jar.load(value)
    name = "a_session_" + project
    if name not in jar:
        sys.exit("session cookie missing")
    cookie = name + "=" + jar[name].coded_value
    jwt = urllib.request.Request(base + "/v1/account/jwts", data=b"{}",
                                 headers={**headers, "Cookie": cookie}, method="POST")
    with urllib.request.urlopen(jwt, timeout=10) as response:
        result = json.loads(response.read())
except Exception:
    sys.exit("authentication failed")
sys.stdout.write(result["jwt"])
"""


def forward_spec(tunnel_port, sut_port=SUT_APP_PORT):
    """Loopback on both ends: the Mac tunnel port forwards to the SUT's loopback service port."""
    return f"127.0.0.1:{tunnel_port}:127.0.0.1:{sut_port}"


def ssh_command(control_path, target, remote):
    """ssh argv that reuses the existing multiplexed master; no new login is created."""
    return ["ssh", "-o", "BatchMode=yes", "-o", f"ControlPath={control_path}", target, remote]


def _checked(argv, stdin=None, timeout=COMMAND_TIMEOUT_SECONDS):
    """Run a command; any failure becomes OSError so the sampler records it instead of dying silently."""
    try:
        proc = subprocess.run(argv, input=stdin, capture_output=True, text=True,
                              timeout=timeout, check=True)
    except (subprocess.SubprocessError, OSError) as exc:
        raise OSError(f"command failed: {type(exc).__name__}") from exc
    return proc.stdout


def run_local(argv):
    """Mac-side read-only probe command."""
    return _checked(argv)


def remote_argv_runner(control_path, target, timeout=COMMAND_TIMEOUT_SECONDS):
    """Run an argv on the SUT (quoted), with optional stdin. Verification scans pass a longer timeout."""
    return lambda argv, stdin=None: _checked(ssh_command(control_path, target, shlex.join(argv)), stdin, timeout)


def remote_shell_runner(control_path, target):
    """Run one read-only shell command string on the SUT (the probe command)."""
    return lambda command: _checked(ssh_command(control_path, target, command))


def _forward(control_path, target, operation, tunnel_port, sut_port):
    argv = ["ssh", "-O", operation, "-L", forward_spec(tunnel_port, sut_port),
            "-o", f"ControlPath={control_path}", target]
    _checked(argv)


def _bounded_int(low, high):
    def parse(value):
        number = int(value)
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return number
    return parse


def parse_args(argv):
    parser = argparse.ArgumentParser(description="TUNNEL_REHEARSAL trial (not LAN evidence)")
    parser.add_argument("--platform", choices=tuple(SUT_PORTS), default="ruxbase")
    parser.add_argument("--env-file", help="SUT path to the Supabase .env (supabase only)")
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--rate", type=_bounded_int(1, MAX_RATE), required=True)
    parser.add_argument("--seconds", type=_bounded_int(MIN_SECONDS, MAX_SECONDS), default=10)
    parser.add_argument("--dataset", required=True, help="Mac-side verified fixture directory")
    parser.add_argument("--out-root", required=True, help="parent of the new private trial directory")
    parser.add_argument("--users-file", required=True, help="SUT path to users.local.json (mode 0600)")
    parser.add_argument("--user-email", default=DEFAULT_USER_EMAIL)
    parser.add_argument("--project", help="benchmark compose project name (ruxbase, supabase, appwrite)")
    parser.add_argument("--trail-pid", type=int, help="native TrailBase process id on the SUT (trailbase)")
    parser.add_argument("--ssh-target", required=True, help="SSH alias with an open ControlMaster")
    parser.add_argument("--control-path", required=True)
    parser.add_argument("--tunnel-port", type=_bounded_int(1024, 65535), default=28090)
    parser.add_argument("--k6", default=DEFAULT_K6)
    return parser.parse_args(argv)


def platform_env(args, remote):
    """Credentials for the platform, returned as environment values only. The SUT endpoint host follows
    args.host: loopback for the tunnel rehearsal, the LAN address for LAN runs."""
    host = getattr(args, "host", DEFAULT_SUT_HOST)
    if args.platform == "supabase":
        return fetch_supabase_env(remote, users_file=args.users_file, user_email=args.user_email,
                                  env_file=args.env_file, port=SUPABASE_GATEWAY_PORT, host=host)
    if args.platform == "trailbase":
        return fetch_trailbase_env(remote, users_file=args.users_file, user_email=args.user_email,
                                   port=TRAILBASE_PORT, host=host)
    if args.platform == "appwrite":
        return fetch_appwrite_env(remote, users_file=args.users_file, user_email=args.user_email,
                                  port=APPWRITE_GATEWAY_PORT, project=args.project, host=host)
    return {"BENCH_USER_TOKEN": fetch_user_token(remote, users_file=args.users_file, user_email=args.user_email,
                                                 port=SUT_APP_PORT, host=host)}


def run_rehearsal(args, *, stamp):
    """Fetch credentials, build the tunnel workload, and run one trial with both samplers."""
    remote = remote_argv_runner(args.control_path, args.ssh_target)
    credentials = platform_env(args, remote)
    manifest = dataset.verify(args.dataset)
    origin = f"http://127.0.0.1:{args.tunnel_port}"
    workload = build_rehearsal_workload(args.platform, origin, manifest, args.mode, args.rate, args.seconds,
                                        tunnel_port=args.tunnel_port)
    samplers = rehearsal_samplers(run_local, remote_shell_runner(args.control_path, args.ssh_target),
                                 project=args.project, native_pid=args.trail_pid)
    out = Path(args.out_root) / f"rehearsal-{args.platform}-{args.mode}-{args.rate}-{stamp}"
    receipt = execute_trial(workload=workload, out_dir=out, env=dict(os.environ, **credentials),
                            samplers=samplers, seconds=args.seconds, min_samples=MIN_SAMPLES,
                            trial_label=f"rehearsal-{args.platform}-{args.mode}", k6_path=args.k6)
    return receipt, out


def target_problem(args):
    """Why the SUT target is incomplete for this platform, or None when it is complete."""
    if args.platform == "supabase" and not args.env_file:
        return "--env-file is required for supabase"
    if args.platform == "trailbase" and args.trail_pid is None:
        return "--trail-pid is required for trailbase"
    if args.platform != "trailbase" and not args.project:
        return "--project is required"
    return None


def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    problem = target_problem(args)
    if problem:
        print(f"rehearsal refused: {problem}", file=sys.stderr)
        return 2
    sut_port = SUT_PORTS[args.platform]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    try:
        _forward(args.control_path, args.ssh_target, "forward", args.tunnel_port, sut_port)
    except OSError:
        print("rehearsal blocked: SSH forward could not be opened", file=sys.stderr)
        return 2
    try:
        receipt, out = run_rehearsal(args, stamp=stamp)
    except (OSError, ValueError) as exc:
        print(f"rehearsal blocked: {type(exc).__name__}", file=sys.stderr)
        return 2
    finally:
        _forward(args.control_path, args.ssh_target, "cancel", args.tunnel_port, sut_port)
    print(f"{receipt['status']} {out}")
    return 0 if receipt["status"] == "DIAGNOSTIC_PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
