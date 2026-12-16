#!/usr/bin/env python3
"""Read the application's own request log for a window (admin read, after a run).

Keeps only end time, status, server execution time and path.
"""
import argparse
import calendar
import http.client
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

PAGE = 1000


def slim(row):
    base, fraction = row["created"].rstrip("Z").split(".")
    seconds = calendar.timegm(time.strptime(base, "%Y-%m-%d %H:%M:%S"))
    data = row["data"]
    return {"end_ms": seconds * 1000 + int((fraction + "000")[:3]), "status": data["status"],
            "exec_ms": data["execTime"], "path": data["url"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("checkout", "admin-env", "api-host", "since", "until", "out"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(args.checkout).resolve()))
    import seed_ruxbase as seed

    class PrivateConnection(http.client.HTTPConnection):
        def __init__(self, host, port=None, **kwargs):
            super().__init__(args.api_host, port, **kwargs)

    seed.http.client.HTTPConnection = PrivateConnection
    env = dict(line.split("=", 1) for line in Path(args.admin_env).read_text().splitlines())
    client = seed.Client(18090, 300)
    admin = seed.auth(client, "_superusers", env["BENCH_ADMIN_EMAIL"], env["BENCH_ADMIN_PASSWORD"])
    query = {"filter": f"created >= '{args.since}' && created <= '{args.until}' && data.url ~ '/api/collections/bench_posts/records/'",
             "perPage": PAGE, "sort": "created"}
    rows, page = [], 1
    while True:
        result = seed.ok(client, "GET", "/api/logs?" + urllib.parse.urlencode({**query, "page": page}), admin)
        items = result.get("items", [])
        rows.extend(slim(item) for item in items)
        if len(items) < PAGE:
            break
        page += 1
    with os.fdopen(os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")
    print("LOG_ROWS", len(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
