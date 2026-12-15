#!/usr/bin/env python3
"""Interface-counter sampler for the exploratory trial (context evidence only).

Run on BOTH hosts while the workload executes. Writes JSON lines
{timestamp_ms, trial_id, host, interface, private_ip, rx_bytes, tx_bytes,
retransmits} from /proc/net/dev and /proc/net/snmp (Linux), one per second, in
generator-clock epoch milliseconds: pass the declared clock offset on the SUT
(offset = SUT clock minus generator clock; 0 on the generator). The output is
read by `exploratory_trial.py reconcile`; latency is never subtracted.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import time

import host_admission as h
import link_admission as link

INTERVAL_SECONDS = 1
MAX_SECONDS = 180
IFACE = re.compile(r"[A-Za-z0-9_.-]{1,15}")


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def interface_bytes(raw, interface):
    for line in raw.splitlines():
        name, _, rest = line.partition(":")
        if name.strip() == interface:
            fields = rest.split()
            need(len(fields) >= 16, "malformed interface counters")
            return int(fields[0]), int(fields[8])
    raise ValueError("interface counters not found")


def tcp_retransmits(raw):
    rows = [line.split() for line in raw.splitlines() if line.startswith("Tcp:")]
    need(len(rows) == 2 and "RetransSegs" in rows[0], "tcp counters not found")
    return int(rows[1][rows[0].index("RetransSegs")])


def row(trial_id, host, interface, ip, offset_ms, now_ms, dev, snmp):
    rx, tx = interface_bytes(dev, interface)
    return {"timestamp_ms": now_ms - offset_ms, "trial_id": trial_id, "host": host,
            "interface": interface, "private_ip": ip, "rx_bytes": rx, "tx_bytes": tx,
            "retransmits": tcp_retransmits(snmp)}


def check_scope(args):
    need(re.fullmatch(r"[a-f0-9]{32}", args.trial_id), "invalid trial id")
    need(args.host in ("sut", "generator") and IFACE.fullmatch(args.interface)
         and args.interface != "lo", "invalid host or interface")
    need(args.host == "sut" or args.clock_offset_ms == 0, "generator clock is the reference")
    need(type(args.clock_offset_ms) is int and abs(args.clock_offset_ms) <= 1000, "invalid clock offset")
    need(type(args.seconds) is int and 10 <= args.seconds <= MAX_SECONDS, "invalid duration")
    ip, peer = link.addresses(args.private_ip, args.peer)
    routes = json.loads(h.command(["ip", "-j", "route", "get", peer]))
    link.validate_route(routes, ip, peer)
    need(routes[0]["dev"] == args.interface, "interface is not the private route device")
    return ip


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("trial-id", "host", "interface", "private-ip", "peer", "out"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--clock-offset-ms", type=int, default=0)
    p.add_argument("--seconds", type=int, default=75)
    args = p.parse_args(argv)
    try:
        need(sys.platform == "linux", "Linux required")
        need(not Path(args.out).resolve().is_relative_to(Path(__file__).resolve().parent),
             "output must be outside checkout")
        ip = check_scope(args)
        end = time.monotonic() + args.seconds
        with os.fdopen(os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            while True:
                sample = row(args.trial_id, args.host, args.interface, ip, args.clock_offset_ms,
                             int(time.time() * 1000), Path("/proc/net/dev").read_text(),
                             Path("/proc/net/snmp").read_text())
                f.write(json.dumps(sample, allow_nan=False) + "\n")
                f.flush()
                if time.monotonic() >= end:
                    return 0
                time.sleep(INTERVAL_SECONDS)
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        print(f"Network counter sampling refused: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
