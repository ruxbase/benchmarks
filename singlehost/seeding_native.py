"""Concurrent /api/batch inserts over persistent connections, safe against lost replies."""
from __future__ import annotations

from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
import http.client
from itertools import islice
import json
import threading
import time
from typing import Any, Callable, Iterable

import seed_ruxbase
from singlehost.proc import StackError

# Longer than the engine's 30 s batch transaction limit, so that after a client timeout the
# transaction is over and reading which ids exist gives its final outcome.
REQUEST_TIMEOUT = 45
MAX_RESPONSE = 8 * 1024 * 1024
ATTEMPTS = 3
RETRY_PAUSE = 0.5
AMBIGUOUS_STATUSES = (408, 500, 502, 503, 504)
AMBIGUOUS_ERRORS = (OSError, http.client.HTTPException, ValueError)


class BatchError(StackError):
    pass


class PersistentClient:
    """seed_ruxbase.Client with one kept-alive connection. One instance per thread."""

    def __init__(self, port: int, seconds: float) -> None:
        self.port = port
        self.deadline = time.monotonic() + seconds
        self.connection: http.client.HTTPConnection | None = None

    def request(self, method: str, path: str, token: str | None = None,
                body: Any = None) -> tuple[int, Any]:
        remaining = self.deadline - time.monotonic()
        seed_ruxbase.require(remaining > 0, "setup deadline exceeded")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = token
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        timeout = min(REQUEST_TIMEOUT, remaining)
        if self.connection is None:
            self.connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        elif self.connection.sock is not None:
            self.connection.sock.settimeout(timeout)
        try:
            self.connection.request(method, path, body=data, headers=headers)
            response = self.connection.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise ValueError("response too large")
            return response.status, json.loads(raw) if raw and response.status == 200 else None
        except BaseException:
            self.close()  # The connection state is unknown; the next request opens a new one.
            raise

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None


def _acknowledged(result: Any, ids: list[str]) -> bool:
    return (isinstance(result, list) and len(result) == len(ids)
            and all(isinstance(item, dict) and item.get("status") == 200
                    and (item.get("body") or {}).get("id") == wanted
                    for item, wanted in zip(result, ids)))


def send_batch(client: Any, token: str, table: str, requests: list[dict],
               existing: Callable[[str, list[str]], set[str]]) -> None:
    """Insert one batch exactly once. A batch is one transaction, so after an unclear outcome
    either all of its ids exist (done) or none does (send again). Anything else stops the seed."""
    ids = [request["body"]["id"] for request in requests]
    for attempt in range(ATTEMPTS):
        try:
            status, result = client.request("POST", "/api/batch", token, {"requests": requests})
        except AMBIGUOUS_ERRORS:
            status, result = None, None
        if status == 200 and result is not None:
            if not _acknowledged(result, ids):
                raise BatchError(f"{table}: batch record identity mismatch")
            return
        unclear = status is None or status == 200 or status in AMBIGUOUS_STATUSES
        if not unclear and attempt == 0:
            raise BatchError(f"{table}: batch refused (HTTP {status})")
        found = existing(table, ids)
        if found == set(ids):
            return  # It was committed and only the reply was lost.
        if found:
            raise BatchError(f"{table}: a batch was stored partially")
        if not unclear:
            raise BatchError(f"{table}: batch refused (HTTP {status})")
        time.sleep(RETRY_PAUSE * (attempt + 1))
    raise BatchError(f"{table}: batch outcome still unknown after {ATTEMPTS} attempts")


def insert_table(table: str, bodies: Iterable[dict], *, url: str, token: str, port: int,
                 seconds: float, workers: int, batch_size: int,
                 existing: Callable[[str, list[str]], set[str]],
                 report: Callable[[int], None]) -> None:
    """Send every body; returns only when all are acknowledged. Rows are pulled from `bodies`
    one batch per worker at a time, so memory does not grow with the dataset."""
    source = iter(bodies)
    lock, stop = threading.Lock(), threading.Event()
    done = 0

    def take() -> list[dict]:
        with lock:
            return [{"method": "POST", "url": url, "body": body}
                    for body in islice(source, batch_size)]

    def work() -> None:
        nonlocal done
        client = PersistentClient(port, seconds)
        try:
            while not stop.is_set() and (requests := take()):
                send_batch(client, token, table, requests, existing)
                with lock:
                    done += len(requests)
                    report(done)
        except BaseException:
            stop.set()
            raise
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            futures = [pool.submit(work) for _ in range(workers)]
            wait(futures, return_when=FIRST_EXCEPTION)
        finally:
            stop.set()  # Also on Ctrl-C: in-flight requests finish, no new ones start.
    for future in futures:
        future.result()
