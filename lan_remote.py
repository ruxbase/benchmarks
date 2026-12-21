"""Server-side helper for the local-LAN campaign. Runs on the SUT, read-only except sampling files.

Subcommands:
  verify  --project P --revision R   effective limits, LAN binding and image revision of P
  settle  --project P                wait for active sessions, outbox, jobs and realtime pending to clear
  sample  --project P --out F --seconds N   1 Hz cgroup counters of P's containers, JSON lines
  scan    --project P --dataset D           EX-02 native scan of the persisted canonical rows, JSON
  equalize --project P                       apply the engine's own expired-capture retention rule, JSON
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dataset  # noqa: E402
import fixture_scan_driver  # noqa: E402
import lan_campaign  # noqa: E402
import lan_diagnostic_authorization as lan  # noqa: E402
import settle  # noqa: E402

CGROUP_ROOT = Path("/sys/fs/cgroup")
PSQL = 'psql -X -A -t -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$BENCH_SQL"'


def docker_ids(project):
    out = subprocess.run(["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}"],
                         capture_output=True, text=True, check=True, timeout=30).stdout
    return out.split()


def sql_runner(project):
    """Return sql(query) -> text, executed inside the postgres container of the project."""
    pg = [cid for cid in docker_ids(project)
          if subprocess.run(["docker", "inspect", "-f", "{{index .Config.Labels \"com.docker.compose.service\"}}", cid],
                            capture_output=True, text=True, check=True).stdout.strip() == "postgres"]
    if len(pg) != 1:
        raise ValueError("expected exactly one postgres container in the project")

    def sql(query):
        return subprocess.run(["docker", "exec", "-e", f"BENCH_SQL={query}", pg[0], "sh", "-c", PSQL],
                              capture_output=True, text=True, check=True, timeout=60).stdout
    return sql


def verify(project, revision):
    containers = lan.inspect_containers(project)
    lan.check_limits(containers)
    identity = lan.load_identity()
    app = [c for c in docker_ids(project)
           if subprocess.run(["docker", "inspect", "-f", "{{index .Config.Labels \"com.docker.compose.service\"}}", c],
                             capture_output=True, text=True, check=True).stdout.strip() == "app"]
    if len(app) != 1:
        raise ValueError("expected exactly one app container")
    bindings = subprocess.run(["docker", "port", app[0], "8090"], capture_output=True, text=True,
                              check=True, timeout=30).stdout.split()
    expected = f"{identity['lan_bind']}:{identity['lan_port']}"
    if expected not in bindings or any(b.startswith("127.0.0.1") for b in bindings):
        raise ValueError("app is not bound only to the pinned LAN address")
    label = subprocess.run(["docker", "inspect", "-f",
                            "{{index .Config.Labels \"org.opencontainers.image.revision\"}}", app[0]],
                           capture_output=True, text=True, check=True).stdout.strip()
    return {"project": project, "revision": revision, "limits": "VERIFIED",
            "binding": expected, "image_revision": label, "app_container": app[0]}


def container_cgroup(cid):
    full = subprocess.run(["docker", "inspect", "-f", "{{.Id}}", cid], capture_output=True,
                          text=True, check=True).stdout.strip()
    return CGROUP_ROOT / "system.slice" / f"docker-{full}.scope"


def read_counters(cgroup):
    cpu = lan_campaign.parse_cpu_stat((cgroup / "cpu.stat").read_text())
    io = lan_campaign.parse_io_stat((cgroup / "io.stat").read_text())
    return {"cpu_usage_usec": cpu["usage_usec"], "cpu_user_usec": cpu["user_usec"],
            "cpu_system_usec": cpu["system_usec"],
            "memory_current": int((cgroup / "memory.current").read_text()),
            "memory_peak": int((cgroup / "memory.peak").read_text()),
            "io_rbytes": io["rbytes"], "io_wbytes": io["wbytes"], "io_rios": io["rios"], "io_wios": io["wios"],
            "pids": int((cgroup / "pids.current").read_text())}


def sample(project, out, seconds, interval=1.0):
    """1 Hz counters of each container's cgroup for `seconds`, one JSON object per line."""
    cgroups = {cid: container_cgroup(cid) for cid in docker_ids(project)}
    if not cgroups:
        raise ValueError("no containers to sample")
    with open(out, "x", encoding="utf-8") as fp:
        start = time.monotonic()
        while time.monotonic() - start < seconds:
            tick = time.time()
            for cid, cg in cgroups.items():
                fp.write(json.dumps({"wall_ms": int(tick * 1000), "container": cid[:12],
                                     **read_counters(cg)}) + "\n")
            fp.flush()
            time.sleep(max(0.0, interval - (time.time() - tick)))


def app_container(project):
    """The single app container of the project, as (short id, image revision label)."""
    app = [c for c in docker_ids(project)
           if subprocess.run(["docker", "inspect", "-f", "{{index .Config.Labels \"com.docker.compose.service\"}}", c],
                             capture_output=True, text=True, check=True).stdout.strip() == "app"]
    if len(app) != 1:
        raise ValueError("expected exactly one app container")
    label = subprocess.run(["docker", "inspect", "-f",
                            "{{index .Config.Labels \"org.opencontainers.image.revision\"}}", app[0]],
                           capture_output=True, text=True, check=True).stdout.strip()
    return app[0][:12], label


def scan(project, dataset_dir):
    """Native scan of the persisted canonical rows. The observation time is taken before the
    first query, so it bounds when the persisted state was read."""
    observed_ms = int(time.time() * 1000)
    manifest = dataset.verify(dataset_dir)
    tables = fixture_scan_driver.scan_tables(sql_runner(project), manifest)
    container, revision = app_container(project)
    return {"project": project, "container": container, "image_revision": revision,
            "manifest_sha256": hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest(),
            "observed_unix_ms": observed_ms, "tables": tables}


DELETE_EXPIRED_CAPTURES = ("DELETE FROM _realtime_events WHERE id LIKE 'rt.capture.%' "
                           "AND capture_expires_at <= clock_timestamp();")
DELETED_PATTERN = re.compile(r"^DELETE (\d+)$", re.MULTILINE)


def equalize(project):
    """Remove expired capture rows with the engine maintenance predicate (maintenance.go deletes
    rt.capture rows with capture_expires_at <= now()). This does NOT reproduce the engine's same-statement
    replay-gap insert, so an equalized copy is not the engine's own retention state. Returns before/after."""
    sql = sql_runner(project)
    before = settle.snapshot(sql)
    output = sql(DELETE_EXPIRED_CAPTURES)
    matched = DELETED_PATTERN.search(output)
    if not matched:
        raise ValueError("unexpected delete output")
    after = settle.snapshot(sql)
    return {"before": before, "deleted": int(matched.group(1)), "after": after}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--project", required=True)
    v.add_argument("--revision", required=True)
    s = sub.add_parser("settle")
    s.add_argument("--project", required=True)
    m = sub.add_parser("sample")
    m.add_argument("--project", required=True)
    m.add_argument("--out", required=True)
    m.add_argument("--seconds", type=int, required=True)
    q = sub.add_parser("equalize")
    q.add_argument("--project", required=True)
    e = sub.add_parser("scan")
    e.add_argument("--project", required=True)
    e.add_argument("--dataset", required=True)
    a = p.parse_args(argv)
    if a.cmd == "verify":
        print(json.dumps(verify(a.project, a.revision), sort_keys=True))
    elif a.cmd == "equalize":
        print(json.dumps(equalize(a.project), sort_keys=True))
    elif a.cmd == "scan":
        print(json.dumps(scan(a.project, a.dataset), sort_keys=True))
    elif a.cmd == "settle":
        print(json.dumps(settle.wait_settled(sql_runner(a.project), quiet_seconds=5, timeout_seconds=300),
                         sort_keys=True))
    else:
        sample(a.project, a.out, a.seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
