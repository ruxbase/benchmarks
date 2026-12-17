#!/usr/bin/env python3
"""LOCAL_BARE_METAL_LAN Supabase profile: pinned override, envelope check and Auth users.

The override pins each of the 11 compose services to its locked digest, sets zero-swap
limits inside the shared 5 CPU / 6 GiB envelope, and publishes only the API gateway on
loopback. check_model verifies the rendered compose model, not the intent.
"""

import argparse
import http.client
import json
import os
import re
import secrets
import sys
import uuid
from pathlib import Path

import dataset

ROOT = Path(__file__).resolve().parent
LOCK_PATH = ROOT / "configs" / "local-lan-images.json"
PLATFORM = "supabase"
GATEWAY_SERVICE = "api-gw"
GATEWAY_PORT = 18080
GATEWAY_TARGET_PORT = 8000
CPU_CEILING = 5
MEMORY_CEILING_MIB = 6 * 1024
MIB = 1024 * 1024
UUID_RE = re.compile(r"[0-9a-f-]{36}")

# Service -> locked source image (from the pinned self-hosted compose at d65dacdb).
SERVICE_IMAGES = {
    "studio": "supabase/studio:2026.11.30-sha-2135b29",
    "api-gw": "envoyproxy/envoy:v1.39.6",
    "auth": "supabase/gotrue:v2.199.0",
    "rest": "postgrest/postgrest:v14.18",
    "realtime": "supabase/realtime:v2.177.1",
    "storage": "supabase/storage-api:v1.98.7",
    "imgproxy": "ghcr.io/imgproxy/imgproxy:v4.0.25",
    "meta": "supabase/postgres-meta:v0.100.1",
    "functions": "supabase/edge-runtime:v1.79.2",
    "db": "supabase/postgres:17.6.1.136",
    "supavisor": "supabase/supavisor:2.10.2",
}

# Service -> (cpus, memory MiB). Zero swap. Sums to 5.0 CPU and 4352 MiB.
LIMITS = {
    "studio": (0.25, 256),
    "api-gw": (0.25, 128),
    "auth": (0.5, 256),
    "rest": (0.5, 256),
    "realtime": (0.5, 384),
    "storage": (0.25, 256),
    "imgproxy": (0.25, 128),
    "meta": (0.25, 128),
    "functions": (0.25, 256),
    "db": (1.75, 2048),
    "supavisor": (0.25, 256),
}


def locked_images():
    data = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    return data["platforms"][PLATFORM]["images"]


def pinned_ref(ref):
    for entry in locked_images():
        if entry["ref"] == ref:
            pinned = entry["pinned_ref"]
            if not pinned.startswith(ref + "@sha256:"):
                raise ValueError("locked digest does not match its tag")
            return pinned
    raise ValueError(f"image not in the locked Supabase set: {ref}")


def render_override(*, gateway_port):
    """Compose override: pinned images, zero-swap limits, loopback gateway only."""
    lines = ["services:"]
    for name in SERVICE_IMAGES:
        cpus, mem_mib = LIMITS[name]
        lines += [
            f"  {name}:",
            f"    image: \"{pinned_ref(SERVICE_IMAGES[name])}\"",
            f"    cpus: {cpus}",
            f"    mem_limit: {mem_mib}m",
            f"    memswap_limit: {mem_mib}m",
        ]
        if name == GATEWAY_SERVICE:
            lines += ["    ports: !override", f"      - \"127.0.0.1:{gateway_port}:{GATEWAY_TARGET_PORT}\""]
        else:
            lines += ["    ports: !reset []"]
    return "\n".join(lines) + "\n"


def _published(service):
    return service.get("ports") or []


def check_model(model, *, gateway_port):
    """Verify a rendered compose model: pins, loopback-only publishing, zero swap, envelope."""
    services = model.get("services", {})
    if set(services) != set(SERVICE_IMAGES):
        raise ValueError("rendered services differ from the locked set")
    total_cpus = 0.0
    total_mem = 0
    for name, ref in SERVICE_IMAGES.items():
        svc = services[name]
        if svc.get("image") != pinned_ref(ref):
            raise ValueError(f"{name} is not running its locked digest")
        mem = int(svc.get("mem_limit", 0))
        if mem <= 0 or int(svc.get("memswap_limit", -1)) != mem:
            raise ValueError(f"{name} allows swap or has no memory limit")
        total_cpus += float(svc.get("cpus", 0))
        total_mem += mem
        _check_ports(name, svc, gateway_port)
    if total_cpus > CPU_CEILING or total_mem > MEMORY_CEILING_MIB * MIB:
        raise ValueError("rendered limits exceed the shared envelope")
    return {"services": len(services), "cpus": total_cpus, "mem_bytes": total_mem}


def _check_ports(name, svc, gateway_port):
    ports = _published(svc)
    if name != GATEWAY_SERVICE:
        if ports:
            raise ValueError(f"{name} publishes a port")
        return
    if len(ports) != 1:
        raise ValueError("gateway must publish exactly one port")
    port = ports[0]
    if str(port.get("host_ip")) != "127.0.0.1" or str(port.get("published")) != str(gateway_port):
        raise ValueError("gateway is not bound to the approved loopback port")


def create_auth_users(users, post, *, service_key):
    """Create one confirmed Auth user per canonical record. Returns (id map, credentials).

    `post(path, body, headers)` returns (status, json). Any rejection fails closed.
    Passwords are random per user and returned only for the private credential file.
    """
    mapping, credentials, seen = {}, {}, set()
    headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}"}
    for canonical_id, entry in users.items():
        password = secrets.token_urlsafe(24)
        body = {"email": entry["email"], "password": password, "email_confirm": True}
        status, result = post("/auth/v1/admin/users", body, headers)
        if status != 200:
            raise ValueError(f"Auth user creation rejected with status {status}")
        auth_id = result.get("id")
        if not isinstance(auth_id, str) or not UUID_RE.fullmatch(auth_id) or auth_id in seen:
            raise ValueError("Auth user identifier missing, malformed or duplicated")
        seen.add(auth_id)
        mapping[canonical_id] = auth_id
        credentials[canonical_id] = {"email": entry["email"], "password": password}
    return mapping, credentials


def write_private_json(path, payload):
    """Create a new owner-only JSON file. Existing files are never overwritten."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as fp:
        json.dump(payload, fp)


def env_value(text, key):
    """Return one KEY=value from an env file without exposing any other line."""
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator and name == key and value:
            return value
    raise ValueError(f"{key} is not set")


def post_json(port):
    """Loopback JSON POST to the stack gateway. Non-JSON error bodies yield an empty object."""
    def post(path, body, headers):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        try:
            connection.request("POST", path, body=json.dumps(body).encode(),
                               headers={**headers, "Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read()
        finally:
            connection.close()
        try:
            return response.status, json.loads(raw) if raw else {}
        except ValueError:
            return response.status, {}
    return post


def create_auth_command(args):
    service_key = env_value(Path(args.env_file).read_text(encoding="utf-8"), "SERVICE_ROLE_KEY")
    manifest = dataset.verify(args.dataset)
    users = {r["id"]: {"email": r["email"]}
             for r in dataset.rows("users", manifest["post_count"], manifest["seed"])}
    os.mkdir(args.out_dir, 0o700)
    mapping, credentials = create_auth_users(users, post_json(args.port), service_key=service_key)
    write_private_json(os.path.join(args.out_dir, "auth-users.local.json"), credentials)
    write_private_json(os.path.join(args.out_dir, "auth-map.json"), mapping)
    print(json.dumps({"status": "AUTH_USERS_CREATED", "users": len(mapping)}))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="LOCAL_BARE_METAL_LAN Supabase profile")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("override", help="print the pinned compose override")
    create = commands.add_parser("create-auth", help="create 200 confirmed Auth users via the gateway")
    create.add_argument("--dataset", required=True)
    create.add_argument("--env-file", required=True)
    create.add_argument("--out-dir", required=True, help="new owner-only directory")
    create.add_argument("--port", type=int, default=GATEWAY_PORT)
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    if args.command == "override":
        print(render_override(gateway_port=GATEWAY_PORT), end="")
        return 0
    return create_auth_command(args)


if __name__ == "__main__":
    raise SystemExit(main())
