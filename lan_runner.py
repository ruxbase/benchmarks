"""Mac-side execution of the matched local-LAN campaign (generator on the Mac, SUT on the LAN).

Per measured trial: switch to the trial's revision (only one stack runs at a time), restore the
verified snapshot, verify limits/binding/image revision, wait for settle, mint an ordinary-user
token, run an unrecorded warm-up, then run the measured 10 s trial through read_bench.run.
Server-side cgroup sampling and Mac-side k6 CPU sampling run alongside the measured trial.
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import dataset
import lan_campaign as lc
import lan_clock
import lan_config
import lan_diagnostic_authorization as lan
import lan_confirmation
import lan_ex02
import lan_generator
import read_bench

CONFIG = lan_config.load()
HOST = CONFIG["host"]
SSH_CONTROL = ["-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/rb-lan-%C", "-o", "ControlPersist=900"]
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=30", *SSH_CONTROL, HOST]
CLOCK_PROBES = 20
REMOTE_ROOT = CONFIG["remote_root"]
REMOTE_BENCH = f"{REMOTE_ROOT}/bench/benchmarks"
REMOTE_PY = f"python3 {REMOTE_BENCH}/lan_remote.py"
ORIGIN = CONFIG["origin"]
PROJECT = CONFIG["projects"]
DEPLOY = {rev: f"{REMOTE_ROOT}/deploy/{rev}" for rev in PROJECT}
SNAPSHOT = {rev: f"{REMOTE_ROOT}/snapshots-equalized/{rev}" for rev in PROJECT}  # equalized copies; originals kept
FIXTURE = {rev: f"{REMOTE_ROOT}/medium/{rev}/fixture" for rev in PROJECT}
PING_PATTERN = re.compile(r"min/avg/max/stddev = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms")
SAMPLER_SECONDS = 20
WARMUP_SECONDS = 10


def ssh(command, timeout=1800):
    return subprocess.run([*SSH, command], capture_output=True, text=True, timeout=timeout, check=True).stdout


def parse_ping_stats(text):
    """Return min/avg/max/stddev in ms from macOS ping output."""
    m = PING_PATTERN.search(text)
    if not m:
        raise ValueError("no ping statistics in output")
    minimum, average, maximum, stddev = (float(v) for v in m.groups())
    return {"min_ms": minimum, "avg_ms": average, "max_ms": maximum, "stddev_ms": stddev}


def build_trial_record(trial, stack, restore, settle_before, settle_after, ping, k6_cpu, status):
    """One auditable record per measured trial. No credential values are stored."""
    return {"index": trial["index"], "workload": trial["workload"], "rate": trial["rate"],
            "repetition": trial["repetition"], "position": trial["position"],
            "revision": trial["revision"], "status": status, "stack": stack,
            "restore": restore, "settle_before": settle_before, "settle_after": settle_after,
            "ping": ping, "generator_k6_cpu": k6_cpu}


def switch_stack(target):
    other = "candidate" if target == "baseline" else "baseline"
    ssh(f"cd {DEPLOY[other]} && docker compose --env-file .env -f compose.json -f envelope.override.yml stop "
        f">/dev/null 2>&1; cd {DEPLOY[target]} && docker compose --env-file .env -f compose.json "
        f"-f lan.override.yml up -d --wait --wait-timeout 240 >/dev/null 2>&1; echo switched")
    return json.loads(ssh(f"{REMOTE_PY} verify --project {PROJECT[target]} --revision {target}"))


def parse_restore(text):
    """The restore must report RESTORED_AND_SCAN_MATCHED; anything else fails the trial."""
    result = json.loads(text)
    if result.get("status") != "RESTORED_AND_SCAN_MATCHED":
        raise ValueError("restore did not verify against the fixture manifest")
    return result


def restore(target, snapshot=None):
    snapshot = snapshot or SNAPSHOT[target]
    out = ssh(f"cd {REMOTE_BENCH} && python3 fixture_restore.py restore --deployment {DEPLOY[target]} "
              f"--snapshot {snapshot} --dataset {FIXTURE[target]} 2>/dev/null", timeout=1800)
    return parse_restore(out)


def load_trial_summary(out_dir):
    """The k6 trial summary from the read runner's receipt for this trial directory."""
    receipt = json.loads((Path(out_dir) / "receipt.json").read_text())
    trials = receipt.get("trials", [])
    if len(trials) != 1:
        raise ValueError("expected exactly one trial in the runner receipt")
    return trials[0]


def settle(target):
    return json.loads(ssh(f"{REMOTE_PY} settle --project {PROJECT[target]}", timeout=900))


def mint_token(users_path, origin=ORIGIN):
    """Log in as the ordinary user u0 over the LAN origin. The token is returned, never logged."""
    users = json.loads(Path(users_path).read_text())
    entry = users[dataset.record_id("u", 0)]
    body = json.dumps({"identity": entry["email"], "password": entry["password"]}).encode()
    request = urllib.request.Request(f"{origin}/api/collections/bench_users/auth-with-password",
                                     data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())["token"]


def ping_lan(count=10):
    out = subprocess.run(["ping", "-c", str(count), "-i", "0.2", CONFIG["lan_address"]],
                         capture_output=True, text=True, timeout=60).stdout
    return parse_ping_stats(out)


class GeneratorSampler(threading.Thread):
    """Samples the k6 process cumulative CPU time and RSS on the Mac once per second.
    CPU utilization is the CPU-time delta over the wall-clock delta (see lan_generator)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.stop_event = threading.Event()
        self.samples = []

    def run(self):
        while not self.stop_event.is_set():
            pids = subprocess.run(["pgrep", "-f", "workloads/point-read.js"],
                                  capture_output=True, text=True).stdout.split()
            for pid in pids:
                row = subprocess.run(["ps", "-o", "time=,rss=", "-p", pid],
                                     capture_output=True, text=True).stdout.split()
                if len(row) == 2:
                    self.samples.append({"wall_s": time.time(), "cpu_s": lan_generator.cpu_seconds(row[0]),
                                         "rss_kib": int(row[1])})
            self.stop_event.wait(1.0)

    def summary(self):
        if len(self.samples) < 2:
            return {"status": "UNAVAILABLE", "reason": "fewer than two k6 samples observed"}
        pairs = list(zip(self.samples, self.samples[1:]))
        utilization = [lan_generator.instant_utilization(a["cpu_s"], a["wall_s"], b["cpu_s"], b["wall_s"])
                       for a, b in pairs]
        return {"status": "OBSERVED", "samples": len(self.samples),
                "cpu_percent_mean": sum(utilization) / len(utilization),
                "cpu_percent_peak_1s": max(utilization),
                "rss_kib_peak": max(s["rss_kib"] for s in self.samples)}


def coverage_ok(samples, window):
    """True when the 1 Hz samples start before the measured window and reach its end (one tick)."""
    if not samples:
        return False
    times = [row["wall_ms"] for row in samples]
    return min(times) <= window["start_unix_ms"] and max(times) >= window["end_unix_ms"] - 1000


def sampler_name(campaign, index):
    """Unique per campaign and trial, so a stale file can never be mistaken for a new sample."""
    return f"{campaign}-trial-{index:02d}"


def measure_clock_offset(probes=CLOCK_PROBES):
    """Offset of the SUT clock from the Mac clock, from the lowest round-trip of persistent-ssh probes.
    The estimate is a bound (uncertainty = half the round trip), not an NTP-quality synchronisation."""
    samples = []
    for _ in range(probes):
        before = int(time.time() * 1000)
        server = int(ssh("python3 -c 'import time;print(int(time.time()*1000))'").strip())
        samples.append((before, server, int(time.time() * 1000)))
    return lan_clock.best_probe(samples)


def start_server_sampler(target, name):
    """Background sampler; its exit status is written beside the samples and checked on fetch."""
    ssh(f"nohup sh -c '{REMOTE_PY} sample --project {PROJECT[target]} "
        f"--out {REMOTE_ROOT}/samples/{name}.jsonl --seconds {SAMPLER_SECONDS}; "
        f"echo $? > {REMOTE_ROOT}/samples/{name}.status' >/dev/null 2>&1 & echo started")


def fetch_server_sample(name, local_dir):
    """Copy the samples and return (local path, sampler exit status)."""
    Path(local_dir).mkdir(parents=True, exist_ok=True)
    local = Path(local_dir) / f"{name}.jsonl"
    subprocess.run(["scp", "-q", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                    f"{HOST}:{REMOTE_ROOT}/samples/{name}.jsonl", str(local)], check=True, timeout=120)
    status = ssh(f"cat {REMOTE_ROOT}/samples/{name}.status 2>/dev/null || echo missing").strip()
    return local, status


def read_samples(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def prepare_trial(trial, current, users_paths):
    """Stack, restore, verify, settle, token. Returns (stack, restore, settle_before)."""
    stack = switch_stack(trial["revision"]) if trial["revision"] != current else \
        json.loads(ssh(f"{REMOTE_PY} verify --project {PROJECT[trial['revision']]} "
                       f"--revision {trial['revision']}"))
    restored = restore(trial["revision"])
    settled = settle(trial["revision"])
    os.environ["BENCH_USER_TOKEN"] = mint_token(users_paths[trial["revision"]])
    return stack, restored, settled


def timed(stages, name, fn, *args):
    """Run one stage and record its wall-clock duration in seconds."""
    started = time.monotonic()
    result = fn(*args)
    stages[name] = round(time.monotonic() - started, 3)
    return result


def expected_digests(fixture_local):
    manifest = dataset.verify(Path(fixture_local))
    return {table: info["sha256"] for table, info in manifest["tables"].items()}


def trial_status(code, covered, ex02):
    if code != 0:
        return "FAILED_RECORDED"
    return "DIAGNOSTIC_PASS" if covered and ex02["status"] == "EX02_PASS" else "INVALID_EVIDENCE"


def finish_trial(trial, root, sample_name, sampler_started, code, pre_raw, expected, stages):
    """Stop the server sampler, fetch its samples, take the post-trial scan and evaluate EX-02."""
    time.sleep(max(0.0, sampler_started + SAMPLER_SECONDS + 1 - time.monotonic()))
    local_samples, sampler_status = fetch_server_sample(sample_name, root / "samples")
    k6_trial = load_trial_summary(root / f"trial-{trial['index']:02d}")
    samples = read_samples(local_samples)
    covered = sampler_status == "0" and coverage_ok(samples, k6_trial["measurement_window"])
    post_raw = timed(stages, "post_scan", ex02_scan_raw, trial["revision"])
    verdict = lan_ex02.evaluate_trial(pre_raw, post_raw, f"trial-{trial['index']:02d}",
                                      k6_trial["measurement_window"], expected)
    return k6_trial, samples, covered, verdict, sampler_status


def require_warmup_success(code):
    """A warm-up that fails must stop the trial; its window is not evidence, but a failing SUT is."""
    if code != 0:
        raise ValueError("warm-up did not complete cleanly; trial aborted before its measured window")


def ex02_scan_raw(revision):
    return json.loads(ssh(f"{REMOTE_PY} scan --project {PROJECT[revision]} --dataset {FIXTURE[revision]}",
                          timeout=900))


def run_one_trial(trial, root, current, users_paths, fixture_local, campaign, expected):
    """Execute one trial end to end and return its record. Stage durations are recorded."""
    name = f"trial-{trial['index']:02d}"
    stages = {}
    clock = timed(stages, "clock_probe", measure_clock_offset)
    stack, restored, settled_before = timed(stages, "switch_restore_settle", prepare_trial, trial, current,
                                            users_paths)
    pre_raw = timed(stages, "pre_scan", ex02_scan_raw, trial["revision"])
    ping = ping_lan()
    warmup = timed(stages, "warmup", read_bench.run, "ruxbase", ORIGIN, str(fixture_local), 0, trial["rate"],
                   WARMUP_SECONDS, 1, True, trial["workload"], 20, 0, str(root / f"{name}-warmup"))
    require_warmup_success(warmup)
    sample_name = sampler_name(campaign, trial["index"])
    start_server_sampler(trial["revision"], sample_name)
    sampler_started = time.monotonic()
    code, k6_cpu = timed(stages, "measured", run_measured, trial, root / name, fixture_local)
    k6_trial, samples, covered, ex02, sampler_status = finish_trial(
        trial, root, sample_name, sampler_started, code, pre_raw, expected, stages)
    settled_after = timed(stages, "settle_after", settle, trial["revision"])
    record = build_trial_record(trial, stack, restored, settled_before, settled_after, ping, k6_cpu,
                                trial_status(code, covered, ex02))
    record.update(k6_trial=k6_trial, clock=clock, stages_seconds=stages, ex02=ex02,
                  sampler={"name": sample_name, "exit": sampler_status, "samples": len(samples),
                           "covered": covered})
    return record


def execute(root, users_paths, fixture_local, plan=None):
    """Run the plan in order. A trial without valid evidence is recorded as INVALID_EVIDENCE and the
    run continues; an operational error stops the run and is recorded as ABORTED."""
    if plan is None:
        plan = lc.executable_plan()
        lc.validate_budget(plan)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    dataset.verify(Path(fixture_local))
    os.environ[lan.ENV_FLAG] = lan.load_identity()["authorization_marker"]
    records, current = [], None
    expected = expected_digests(fixture_local)
    for trial in plan:
        try:
            record = run_one_trial(trial, root, current, users_paths, fixture_local, root.name, expected)
        except (ValueError, OSError, KeyError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            records.append({"index": trial["index"], "status": "ABORTED", "reason": type(exc).__name__})
            (root / "results.json").write_text(json.dumps(records, indent=2) + "\n")
            raise
        current = trial["revision"]
        records.append(record)
        (root / "results.json").write_text(json.dumps(records, indent=2) + "\n")
    return records


def run_measured(trial, out_dir, fixture_local):
    """Run one measured 10 s trial through the existing read runner over the LAN origin."""
    os.environ[lan.ENV_FLAG] = lan.load_identity()["authorization_marker"]
    sampler = GeneratorSampler()
    sampler.start()
    try:
        code = read_bench.run("ruxbase", ORIGIN, str(fixture_local), 0, trial["rate"], trial["seconds"],
                              1, True, trial["workload"], 20, 0, str(out_dir))
    finally:
        sampler.stop_event.set()
        sampler.join(timeout=10)
    return code, sampler.summary()


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="new output directory")
    parser.add_argument("--fixture", required=True, help="local verified medium fixture directory")
    parser.add_argument("--users-baseline", required=True)
    parser.add_argument("--users-candidate", required=True)
    parser.add_argument("--pilot", action="store_true", help="run one trial per workload instead of the plan")
    parser.add_argument("--confirmation", action="store_true",
                        help="the final ten-trial Query 250 RPS confirmation (lan_confirmation)")
    args = parser.parse_args(argv)
    users = {"baseline": args.users_baseline, "candidate": args.users_candidate}
    plan = None
    if args.confirmation and args.pilot:
        raise SystemExit("--pilot and --confirmation are mutually exclusive")
    if args.confirmation:
        plan = lan_confirmation.build_confirmation_plan()
        lan_confirmation.validate_confirmation_budget(plan)
    elif args.pilot:
        plan = [t for t in lc.trial_plan() if t["rate"] == 100 and t["repetition"] == 1
                and t["position"] == 1]
    records = execute(args.root, users, args.fixture, plan=plan)
    failed = [r for r in records if r.get("status") != "DIAGNOSTIC_PASS"]
    print(f"{len(records)} trials recorded; {len(failed)} not DIAGNOSTIC_PASS")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
