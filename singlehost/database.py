"""PostgreSQL state operations: content digests, dump, restore and template-based reset.

All of them require the application to be stopped by the caller.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any

from singlehost.proc import StackError, checked
from singlehost.topology import DB_NAME, DB_USER

DUMP_IN_CONTAINER = "/tmp/ruxbench.dump"
LONG_TIMEOUT = 3600
SLOT_TIMEOUT = 30
ROLE = re.compile(r"[a-z_][a-z0-9_]{0,62}")
TEMPLATE = re.compile(r"rbsh_template_[a-z]+")
USER_SCHEMA = "n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'"
SESSION = "SET TimeZone='UTC'; SET DateStyle='ISO, MDY'; SET extra_float_digits=1; SET bytea_output='hex';\n"

# One generated query per table: a hash of sorted row hashes, so physical row order is irrelevant.
TABLES_SQL = SESSION + f"""
SELECT format('SELECT json_build_object(''table'', %L, ''rows'', count(*), ''sha256'', '
  'encode(sha256(coalesce(string_agg(h, ''''::bytea ORDER BY h), ''''::bytea)), ''hex'')) '
  'FROM (SELECT sha256(convert_to(t::text, ''UTF8'')) AS h FROM ONLY %I.%I AS t) AS hashed',
  n.nspname || '.' || c.relname, n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND {USER_SCHEMA} ORDER BY 1 \\gexec
"""
INDEXES_SQL = f"""
SELECT json_build_object('name', n.nspname || '.' || c.relname, 'definition',
  pg_get_indexdef(i.indexrelid), 'valid', i.indisvalid AND i.indisready)
FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE {USER_SCHEMA} ORDER BY n.nspname, c.relname
"""
SEQUENCES_SQL = """
SELECT json_build_object('name', schemaname || '.' || sequencename, 'last_value', last_value,
  'increment', increment_by) FROM pg_sequences ORDER BY schemaname, sequencename
"""
# Database roles are cluster-wide, so a dump grants to them but does not contain them.
# `position` keeps their creation order: it decides the role order inside policy definitions.
ROLES_SQL = f"""
SELECT json_build_object('name', rolname, 'plain', NOT (rolsuper OR rolcreaterole OR rolcreatedb
  OR rolcanlogin OR rolreplication OR rolbypassrls), 'inherit', rolinherit,
  'position', row_number() OVER (ORDER BY oid))
FROM pg_roles WHERE rolname NOT LIKE 'pg\\_%' AND rolname <> '{DB_USER}' ORDER BY rolname
"""
MEMBERS_SQL = """
SELECT json_build_object('name', r.rolname || '>' || m.rolname, 'role', r.rolname, 'member',
  m.rolname, 'admin', a.admin_option, 'inherit', a.inherit_option, 'set', a.set_option)
FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.roleid JOIN pg_roles m ON m.oid = a.member
WHERE r.rolname NOT LIKE 'pg\\_%' ORDER BY r.rolname, m.rolname
"""
# The engine keeps only temporary data in UNLOGGED tables and leaves it out of its own backups.
# It also holds transaction ids, which are meaningless in another cluster. So does the realtime
# journal (recent events for reconnecting subscribers): after a restore, the engine makes the first
# patch of a record that seeding had patched wait 2 s for a row whose id lies in the future.
JOURNAL_TABLES = ("_realtime_events", "_realtime_replay_gaps")
CLEAR_TEMPORARY_SQL = f"""
SELECT format('TRUNCATE %I.%I', n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND {USER_SCHEMA} AND (c.relpersistence = 'u'
  OR (n.nspname = 'public' AND c.relname IN {JOURNAL_TABLES})) \\gexec
"""
KINDS = ("tables", "indexes", "sequences", "roles", "members")


def _json_lines(output: str) -> list[dict]:
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def _sections(output: str) -> dict[str, list[dict]]:
    found: dict[str, list[str]] = {}
    name = None
    for line in output.splitlines():
        if line.startswith("::"):
            name = line[2:]
            found[name] = []
        elif name:
            found[name].append(line)
    if set(found) != set(KINDS):
        raise StackError("the database state could not be read completely")
    return {kind: _json_lines("\n".join(lines)) for kind, lines in found.items()}


def content_state(stack: Any, database: str = DB_NAME) -> dict[str, Any]:
    """Digests of every user table's content, every index definition and every sequence position.

    One psql session, because each separate `docker compose exec` adds its start-up time to every
    reset. ON_ERROR_STOP makes any failed query fail the whole read.
    """
    queries = (TABLES_SQL, INDEXES_SQL, SEQUENCES_SQL, ROLES_SQL, MEMBERS_SQL)
    script = "".join(f"\\echo ::{kind}\n{query.rstrip().removesuffix(';')}"
                     + ("\n" if query.rstrip().endswith("\\gexec") else ";\n")
                     for kind, query in zip(KINDS, queries))
    found = _sections(stack.psql(script, database=database, timeout=LONG_TIMEOUT))
    if not found["tables"] or not all(index["valid"] for index in found["indexes"]):
        raise StackError("the database is empty or has an invalid index")
    return {"tables": {t["table"]: {"rows": t["rows"], "sha256": t["sha256"]}
                       for t in found["tables"]},
            "indexes": {i["name"]: i["definition"] for i in found["indexes"]},
            "sequences": {s["name"]: [s["last_value"], s["increment"]] for s in found["sequences"]},
            "roles": {r["name"]: r for r in found["roles"]},
            "members": {m["name"]: m for m in found["members"]}}


def table_rows(stack: Any, database: str = DB_NAME) -> list[tuple[str, dict]]:
    """Every user table's rows, read in one session. The engine's request log is left out."""
    script = (f"SELECT format('SELECT json_build_object(''table'', %L, ''row'', to_jsonb(t)) "
              f"FROM ONLY %s AS t', x.name, x.name) FROM (SELECT format('%I.%I', n.nspname, "
              f"c.relname) AS name FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
              f"WHERE c.relkind = 'r' AND {USER_SCHEMA} AND c.relname <> '_logs' "
              f"ORDER BY 1) x \\gexec\n")
    lines = stack.psql(script, database=database, timeout=LONG_TIMEOUT).split("\n")
    found = [json.loads(line) for line in lines if line.strip()]
    return [(item["table"], item["row"]) for item in found]


def clear_temporary(stack: Any) -> None:
    stack.psql(CLEAR_TEMPORARY_SQL)


def _role_name(name: str) -> str:
    if not ROLE.fullmatch(name):
        raise StackError("unsupported role name in the snapshot")
    return name


def create_roles(stack: Any, state: dict) -> None:
    """Create the engine's cluster-wide roles that this new cluster does not have yet."""
    existing = {r["name"] for r in _json_lines(stack.psql(ROLES_SQL))}
    ordered = sorted(state["roles"].values(), key=lambda role: role["position"])
    missing = [role for role in ordered if role["name"] not in existing]
    if any(not role["plain"] for role in missing):
        raise StackError("the snapshot needs a privileged role; refusing to create it")
    statements = [f"CREATE ROLE {_role_name(r['name'])} NOLOGIN "
                  f"{'INHERIT' if r['inherit'] else 'NOINHERIT'};" for r in missing]
    created = {r["name"] for r in missing}
    statements += [f"GRANT {_role_name(m['role'])} TO {_role_name(m['member'])} WITH "
                   f"ADMIN {m['admin']}, INHERIT {m['inherit']}, SET {m['set']};"
                   for m in state["members"].values() if created & {m["role"], m["member"]}]
    if statements:
        stack.psql("\n".join(statements))


def differences(expected: dict, actual: dict) -> list[str]:
    """Kind and name of everything that differs."""
    return [f"{kind}:{name}" for kind in KINDS
            for name in sorted(expected[kind].keys() | actual[kind].keys())
            if expected[kind].get(name) != actual[kind].get(name)]


def require_same(expected: dict, actual: dict, what: str) -> None:
    changed = differences(expected, actual)
    if changed:
        raise StackError(f"{what} does not match the recorded digests: {', '.join(changed[:5])}")


def normalized_schema(dump: str) -> str:
    """Drop comments, blank lines and the random psql restrict keys of a schema-only dump."""
    kept = [line.rstrip() for line in dump.splitlines()
            if line.strip() and not line.startswith(("--", "\\restrict", "\\unrestrict"))]
    return "\n".join(kept) + "\n"


def schema_digest(stack: Any, database: str = DB_NAME) -> str:
    dump = stack.exec("postgres", "pg_dump", "--schema-only", "-U", DB_USER, "-d", database,
                      label="schema dump", timeout=LONG_TIMEOUT)
    return hashlib.sha256(normalized_schema(dump).encode()).hexdigest()


def _copy(stack: Any, source: str, target: str) -> None:
    checked(stack.runner, ["docker", "cp", "--quiet", source, target], "copying the dump",
            timeout=LONG_TIMEOUT)


def dump_to(stack: Any, path: Path) -> None:
    stack.exec("postgres", "pg_dump", "-Fc", "--no-unlogged-table-data", "-U", DB_USER, "-d", DB_NAME, "-f",
               DUMP_IN_CONTAINER, label="database dump", timeout=LONG_TIMEOUT)
    _copy(stack, f"{stack.container('postgres')}:{DUMP_IN_CONTAINER}", str(path))
    path.chmod(0o600)
    stack.exec("postgres", "rm", "-f", DUMP_IN_CONTAINER, label="removing the dump copy")


def drop_slots(stack: Any, clock: Any = time) -> None:
    """Drop the database's logical slots; a WAL sender can outlive the application briefly."""
    deadline = clock.monotonic() + SLOT_TIMEOUT
    while True:
        stack.psql("SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots "
                   f"WHERE database = '{DB_NAME}' AND NOT active;", database="postgres")
        left = stack.psql(f"SELECT count(*) FROM pg_replication_slots WHERE database = '{DB_NAME}';",
                          database="postgres").strip()
        if left == "0":
            return
        if clock.monotonic() >= deadline:
            raise StackError("a replication slot is still in use")
        clock.sleep(0.5)


def recreate(stack: Any, template: str) -> None:
    """Replace the benchmark database with a copy of `template`.

    FILE_COPY clones the files and checkpoints around it, instead of writing every page to the WAL.
    """
    if template != "template0" and not TEMPLATE.fullmatch(template):
        raise StackError("invalid template database")
    drop_slots(stack)
    stack.psql(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE);\n"
               f"CREATE DATABASE {DB_NAME} TEMPLATE {template} STRATEGY = FILE_COPY;\n",
               database="postgres", timeout=LONG_TIMEOUT)


def restore_from(stack: Any, dump: Path, state: dict) -> None:
    recreate(stack, "template0")
    create_roles(stack, state)
    _copy(stack, str(dump), f"{stack.container('postgres')}:{DUMP_IN_CONTAINER}")
    # docker cp keeps the host uid; the exec user is root, so the 0600 file stays readable.
    stack.exec("postgres", "pg_restore", "--exit-on-error", "-U", DB_USER, "-d", DB_NAME,
               DUMP_IN_CONTAINER, label="database restore", timeout=LONG_TIMEOUT)
    stack.exec("postgres", "rm", "-f", DUMP_IN_CONTAINER, label="removing the dump copy")


def save_template(stack: Any, template: str) -> None:
    """Turn the verified database into the immutable template of this arm.

    Statistics are collected here so that every trial starts with the same planner inputs.
    """
    if not TEMPLATE.fullmatch(template):
        raise StackError("invalid template database")
    stack.psql("VACUUM (ANALYZE);", timeout=LONG_TIMEOUT)
    drop_slots(stack)
    stack.psql(f"ALTER DATABASE {DB_NAME} RENAME TO {template};\n"
               f"ALTER DATABASE {template} WITH IS_TEMPLATE true ALLOW_CONNECTIONS false;\n",
               database="postgres")


def reset(stack: Any, template: str, expected: dict) -> None:
    """Give the stopped application a verified fresh copy; the checkpoint moves the copy's
    dirty pages out of the next measured window."""
    recreate(stack, template)
    require_same(expected, content_state(stack), "the reset database")
    stack.psql("CHECKPOINT;", timeout=LONG_TIMEOUT)
