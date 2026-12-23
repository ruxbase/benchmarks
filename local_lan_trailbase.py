"""TrailBase native profile for LOCAL_BARE_METAL_LAN: admin-API accounts, identity map, fixture import.

Accounts come from the product's admin create-user handler with verified=true and admin=false. The
pinned CLI `user add` and `user verify` write a `verified` column that migration U1785764695 removed,
so both fail on a migrated depot; the CLI `user change-password` path is used only for the built-in
admin account.

Passwords appear only in private (0600) files. No error message carries a password, and CLI calls
never print their argument vector.
"""
import argparse
import http.client
import json
import os
import secrets
import sqlite3
import subprocess
import sys
from pathlib import Path

import competitor_fixtures
import dataset

PASSWORD_BYTES = 24
UUID_BYTES = 16
CLI_TIMEOUT_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 20
LOGIN_PATH = "/api/auth/v1/login"
ADMIN_USER_PATH = "/api/_admin/user"
ADMIN_USERNAME = "admin"
CSRF_HEADER = "CSRF-Token"
RECORD_API_MARKER = 'name: "bench_posts"'
CONFIG_NAME = "config.textproto"
MAIN_DB_PARTS = ("data", "main.db")
ADMIN_FILE = "admin.local.json"
USERS_FILE = "users.local.json"
MAP_FILE = "auth-map.json"


def change_password_argv(binary, depot, user, password):
    """Official CLI password change: hashed by the pinned implementation, updates only password_hash."""
    return [binary, "--depot", depot, "user", "change-password", user, password]


def make_credentials(users, new_password=lambda: secrets.token_urlsafe(PASSWORD_BYTES)):
    """One fresh password per canonical user, keyed by canonical id."""
    return {user["id"]: {"email": user["email"], "password": new_password()} for user in users}


def admin_user_body(email, password):
    """Body for the admin create-user handler: a verified, non-admin account."""
    return {"email": email, "password": password, "verified": True, "admin": False}


def create_accounts(credentials, post):
    """One admin create per canonical user, in order. post(path, body) returns (status, payload)."""
    for entry in credentials.values():
        status, payload = post(ADMIN_USER_PATH, admin_user_body(entry["email"], entry["password"]))
        if status != 200 or "id" not in payload:
            raise OSError(f"admin create-user failed with status {status}")


def admin_login(post, email, password):
    """Auth and CSRF tokens for the built-in admin account. The admin API requires both."""
    status, payload = post(LOGIN_PATH, {"email": email, "password": password})
    if status != 200 or "auth_token" not in payload or "csrf_token" not in payload:
        raise OSError(f"admin login failed with status {status}")
    return payload["auth_token"], payload["csrf_token"]


def http_post(port, path, body, token=None, csrf=None):
    """JSON POST to the loopback app. A non-JSON response body yields an empty payload."""
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if csrf is not None:
        headers[CSRF_HEADER] = csrf
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=HTTP_TIMEOUT_SECONDS)
    try:
        connection.request("POST", path, body=json.dumps(body).encode(), headers=headers)
        response = connection.getresponse()
        raw = response.read()
    finally:
        connection.close()
    try:
        return response.status, (json.loads(raw) if raw else {})
    except ValueError:
        return response.status, {}


def native_identity_map(auth_rows, credentials):
    """Canonical id to the native _user.id as 32 lowercase hex characters, matched by email."""
    by_email = {}
    for raw_id, email in auth_rows:
        if len(raw_id) != UUID_BYTES:
            raise ValueError("native auth identity is not 16 bytes")
        if email in by_email:
            raise ValueError("duplicate auth email")
        by_email[email] = raw_id.hex()
    mapping = {}
    for canonical_id, entry in credentials.items():
        if entry["email"] not in by_email:
            raise ValueError("canonical user has no auth account")
        mapping[canonical_id] = by_email[entry["email"]]
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("native auth identity reused")
    return mapping


def _read_only_connection(db_path):
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def read_auth_rows(db_path):
    """(id bytes, email) for every auth account."""
    connection = _read_only_connection(db_path)
    try:
        return [(bytes(raw_id), email) for raw_id, email in connection.execute("SELECT id, email FROM _user")]
    finally:
        connection.close()


def read_admin_email(db_path):
    """Email of the built-in admin account, which the product creates with the username 'admin'."""
    connection = _read_only_connection(db_path)
    try:
        row = connection.execute("SELECT email FROM _user WHERE username = ?", (ADMIN_USERNAME,)).fetchone()
    finally:
        connection.close()
    if row is None or not row[0]:
        raise ValueError("built-in admin account has no email")
    return row[0]


def execute_seed(db_path, sql_text):
    """Run the exported script. Its BEGIN IMMEDIATE is never committed when a statement fails."""
    connection = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    try:
        connection.executescript(sql_text)
    except sqlite3.Error as exc:
        raise ValueError(f"seed import failed: {exc}") from exc
    finally:
        connection.close()


def append_record_apis(config_path, record_apis_text):
    """Append the exported Record API blocks once. A config that already has them is refused."""
    config = Path(config_path).read_text(encoding="utf-8")
    if RECORD_API_MARKER in config:
        raise ValueError("record apis already configured")
    body = "".join(line for line in record_apis_text.splitlines(keepends=True) if not line.startswith("#"))
    separator = "" if config.endswith("\n") else "\n"
    Path(config_path).write_text(config + separator + body, encoding="utf-8")


def run_checked(argv):
    """Run one CLI call. Failures report the exit status only, never the argument vector."""
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=CLI_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise OSError("trail CLI call timed out") from None
    if result.returncode != 0:
        raise OSError(f"trail CLI call exited with status {result.returncode}")


def write_private_json(path, payload):
    with competitor_fixtures.private_file(path) as fp:
        json.dump(payload, fp)


def read_private_json(path):
    with open(path, encoding="utf-8") as fp:
        return json.load(fp)


def prepare_admin_command(args):
    os.mkdir(args.out_dir, 0o700)
    password = secrets.token_urlsafe(PASSWORD_BYTES)
    run_checked(change_password_argv(args.binary, args.depot, ADMIN_USERNAME, password))
    email = read_admin_email(Path(args.depot, *MAIN_DB_PARTS))
    write_private_json(os.path.join(args.out_dir, ADMIN_FILE), {"email": email, "password": password})
    print(json.dumps({"status": "ADMIN_PREPARED"}))
    return 0


def create_users_command(args):
    manifest = dataset.verify(args.dataset)
    users = competitor_fixtures.canonical_users(manifest)
    admin = read_private_json(os.path.join(args.out_dir, ADMIN_FILE))
    anonymous = lambda path, body: http_post(args.port, path, body)  # noqa: E731
    token, csrf = admin_login(anonymous, admin["email"], admin["password"])
    credentials = make_credentials(users)
    write_private_json(os.path.join(args.out_dir, USERS_FILE), credentials)
    create_accounts(credentials, lambda path, body: http_post(args.port, path, body, token, csrf))
    mapping = native_identity_map(read_auth_rows(Path(args.depot, *MAIN_DB_PARTS)), credentials)
    write_private_json(os.path.join(args.out_dir, MAP_FILE), mapping)
    print(json.dumps({"status": "ACCOUNTS_CREATED", "users": len(mapping)}))
    return 0


def import_export_command(args):
    export = Path(args.export_dir)
    execute_seed(str(Path(args.depot, *MAIN_DB_PARTS)), (export / "seed.sql").read_text(encoding="utf-8"))
    append_record_apis(Path(args.depot, CONFIG_NAME), (export / "record-apis.textproto").read_text(encoding="utf-8"))
    print(json.dumps({"status": "FIXTURE_IMPORTED"}))
    return 0


def parse_args(argv):
    parser = argparse.ArgumentParser(description="LOCAL_BARE_METAL_LAN TrailBase profile")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare-admin", help="set the built-in admin password (new owner-only dir)")
    prepare.add_argument("--binary", required=True)
    prepare.add_argument("--depot", required=True)
    prepare.add_argument("--out-dir", required=True)
    create = commands.add_parser("create-users", help="create verified accounts through the running admin API")
    create.add_argument("--depot", required=True)
    create.add_argument("--dataset", required=True)
    create.add_argument("--out-dir", required=True, help="directory from prepare-admin")
    create.add_argument("--port", type=int, default=4000)
    imported = commands.add_parser("import-export", help="import seed.sql and append Record API blocks")
    imported.add_argument("--depot", required=True)
    imported.add_argument("--export-dir", required=True)
    return parser.parse_args(argv)


COMMANDS = {
    "prepare-admin": prepare_admin_command,
    "create-users": create_users_command,
    "import-export": import_export_command,
}


def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    return COMMANDS[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
