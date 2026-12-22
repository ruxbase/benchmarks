"""The database side of seeding: which ids exist, streamed COPY and streamed content digests."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import threading
from typing import Any, Callable, Iterable

import dataset
from singlehost.proc import StackError
from singlehost.topology import DB_NAME, DB_USER

IDENTIFIER = re.compile(r"[a-z_]{1,63}")
RECORD_ID = re.compile(r"[a-z0-9]{1,32}")
READ_PAGE = 20000
COPY_CHUNK_ROWS = 2000
ESCAPES = str.maketrans({"\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"})


class DatabaseError(StackError):
    pass


def _names(*names: str) -> None:
    if not all(IDENTIFIER.fullmatch(name) for name in names):
        raise DatabaseError("unsupported table or column name")


def existing_ids(stack: Any, table: str, ids: list[str]) -> set[str]:
    _names(table)
    if not all(RECORD_ID.fullmatch(value) for value in ids):
        raise DatabaseError("unsupported record id")
    quoted = ",".join(f"'{value}'" for value in ids)
    return set(stack.psql(f"SELECT id FROM public.{table} WHERE id IN ({quoted});").split())


def require_columns(stack: Any, table: str, columns: list[str]) -> None:
    """COPY fills only the listed columns, so a column the engine adds must stop the fast path."""
    _names(table, *columns)
    found = stack.psql("SELECT column_name FROM information_schema.columns "
                       f"WHERE table_schema = 'public' AND table_name = '{table}';").split()
    if sorted(found) != sorted(columns):
        raise DatabaseError(f"{table}: the table columns are not the ones the fast path fills")


def table_digest(stack: Any, table: str, columns: list[str]) -> dict[str, Any]:
    """The manifest's digest form (rows and SHA-256 of canonical JSON lines in id order),
    computed from what the database holds. Read in pages, so memory stays bounded."""
    _names(table, *columns)
    pairs = ", ".join(f"'{c}', {c}" for c in columns)
    hasher, count, last = hashlib.sha256(), 0, ""
    while True:
        lines = stack.psql(f"SELECT json_build_object({pairs}) FROM public.{table} "
                           f"WHERE id > '{last}' ORDER BY id LIMIT {READ_PAGE};",
                           timeout=600).splitlines()
        for line in lines:
            row = json.loads(line)
            hasher.update(dataset.encoded(row))
        count += len(lines)
        if len(lines) < READ_PAGE:
            return {"rows": count, "sha256": hasher.hexdigest()}
        last = row["id"]
        if not RECORD_ID.fullmatch(last):
            raise DatabaseError(f"{table}: unexpected record id")


def copy_text(value: Any) -> str:
    """One field in COPY's text format."""
    if isinstance(value, bool):
        return "t" if value else "f"
    return str(value).translate(ESCAPES)


def _write_script(pipe: Any, tables: Iterable[tuple[str, list[str], Iterable[dict]]],
                  report: Callable[[str, int], None]) -> None:
    """One transaction. COMMIT is written only after every row, so a source or pipe failure
    ends the session with nothing committed."""
    pipe.write(b"BEGIN;\n")
    for table, columns, rows in tables:
        _names(table, *columns)
        pipe.write(f"COPY public.{table} ({','.join(columns)}) FROM STDIN;\n".encode())
        chunk, count = [], 0
        for row in rows:
            chunk.append("\t".join(copy_text(row[c]) for c in columns) + "\n")
            if len(chunk) == COPY_CHUNK_ROWS:
                pipe.write("".join(chunk).encode())
                count, chunk = count + len(chunk), []
                report(table, count)
        pipe.write(("".join(chunk) + "\\.\n").encode())
        report(table, count + len(chunk))
    pipe.write(b"COMMIT;\n")


def copy_rows(stack: Any, tables: Iterable[tuple[str, list[str], Iterable[dict]]], *,
              timeout: float, report: Callable[[str, int], None] = lambda *_: None) -> None:
    """Stream rows through `docker exec -i ... psql`; constraints, triggers and durability
    settings stay as the server has them."""
    command = ["docker", "exec", "-i", stack.container("postgres"), "psql", "-Xq",
               "-v", "ON_ERROR_STOP=1", "-U", DB_USER, "-d", DB_NAME]
    # Server messages can quote row data, so they are neither shown nor kept.
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                   stderr=errors)
        watchdog = threading.Timer(timeout, process.kill)
        watchdog.start()
        try:
            try:
                _write_script(process.stdin, tables, report)
                process.stdin.close()
            except BrokenPipeError:
                pass  # psql stopped early; its exit status says so.
            code = process.wait(timeout=timeout)
        except BaseException:
            _abandon(process)
            raise
        finally:
            watchdog.cancel()
    if code != 0:
        raise DatabaseError(f"COPY failed (exit {code})")


def _abandon(process: Any) -> None:
    """End of input makes psql leave without COMMIT; kill it only if it does not."""
    try:
        process.stdin.close()
        process.wait(timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        process.kill()
