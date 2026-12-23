#!/usr/bin/env python3
"""Print one ordinary tenant-0 user token on stdout, for piping to the Generator.

Run on the SUT. Signs in as the ordinary user from the seed output, never as an
administrator. Nothing else is written to stdout.
"""
import argparse
import http.client
import json
import sys
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("checkout", "users", "api-host"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(args.checkout).resolve()))
    import dataset
    import seed_ruxbase as seed

    class PrivateConnection(http.client.HTTPConnection):
        def __init__(self, host, port=None, **kwargs):
            super().__init__(args.api_host, port, **kwargs)

    seed.http.client.HTTPConnection = PrivateConnection
    user_id = dataset.record_id("u", 0)
    credential = json.loads(Path(args.users).read_text())[user_id]
    client = seed.Client(18090, 60)
    sys.stdout.write(seed.auth(client, seed.NAMES["users"], credential["email"], credential["password"], user_id))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
