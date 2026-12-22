"""Evidence files of one run. Everything written here must be publishable."""
from __future__ import annotations

import json
from pathlib import Path
import secrets
import time
from typing import Any

from singlehost import redact
from singlehost.proc import StackError

NOT_MEASURED = "NOT_MEASURED"


class RunDirectory:
    def __init__(self, output: str | Path) -> None:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        self.run_id = f"{stamp}-{secrets.token_hex(4)}"
        self.path = Path(output) / self.run_id
        self.path.mkdir(parents=True, exist_ok=False)
        for name in ("measurements.jsonl", "resources.jsonl"):
            (self.path / name).touch()

    def _text(self, name: str, value: Any, **style: Any) -> str:
        text = json.dumps(redact.scrub_value(value), sort_keys=True, allow_nan=False, **style)
        redact.assert_clean(name, text)
        return text + "\n"

    def write_json(self, name: str, value: Any) -> None:
        (self.path / name).write_text(self._text(name, value, indent=2), encoding="utf-8")

    def append(self, name: str, row: dict) -> None:
        """Rows are flushed one by one, so an interrupted run keeps its evidence."""
        with (self.path / name).open("a", encoding="utf-8") as handle:
            handle.write(self._text(name, row))


def new_checks() -> dict[str, dict]:
    names = ("source_verified", "native_architecture", "effective_limits", "snapshot_restored",
             "trial_resets", "measurements")
    return {name: {"status": "NOT_RUN", "detail": ""} for name in names}


def check_measurements(rows: list[dict], planned: int) -> dict[str, str]:
    counts = {s: sum(r["status"] == s for r in rows) for s in sorted({r["status"] for r in rows})}
    passed = len(rows) == planned and set(counts) <= {"VALID", "UNSUPPORTED"} and "VALID" in counts
    detail = ", ".join(f"{status}: {n}" for status, n in counts.items()) or "no trials"
    return {"status": "PASS" if passed else "FAIL", "detail": f"{detail} (planned {planned})"}


def validation(checks: dict[str, dict]) -> dict[str, Any]:
    """UNSUPPORTED is a recorded engine capability gap, not a failure; NOT_RUN is a failure."""
    passed = all(check["status"] in ("PASS", "UNSUPPORTED") for check in checks.values())
    return {"status": "PASS" if passed else "FAIL", "checks": checks}


def safe_reason(error: BaseException) -> str:
    """Only our own messages are free of paths and server output; others give their class."""
    return str(error) if isinstance(error, StackError) else type(error).__name__
