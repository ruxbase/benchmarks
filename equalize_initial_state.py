"""Create equalized disposable snapshots for the final confirmation.

For each revision: restore the ORIGINAL verified snapshot, remove expired realtime capture rows
(capture_expires_at <= now, the engine maintenance predicate; replay-gap rows are NOT reproduced), settle, then snapshot into a NEW directory.
Original snapshot directories are never written. Output: one JSON record per revision.
"""
import json
import sys
from pathlib import Path

import lan_runner as lr

EQUALIZED_DIR = "snapshots-equalized"


def remote_json(command, timeout=1800):
    return json.loads(lr.ssh(command, timeout=timeout))


def equalize_revision(rev):
    lr.switch_stack(rev)
    restored = lr.restore(rev)
    settled_before = lr.settle(rev)
    removed = remote_json(f"{lr.REMOTE_PY} equalize --project {lr.PROJECT[rev]}")
    settled_after = lr.settle(rev)
    target = f"{lr.REMOTE_ROOT}/{EQUALIZED_DIR}/{rev}"
    snap = remote_json(f"cd {lr.REMOTE_BENCH} && python3 fixture_restore.py snapshot "
                       f"--deployment {lr.DEPLOY[rev]} --out {target}")
    return {"revision": rev, "original_snapshot": lr.SNAPSHOT[rev], "restore": restored,
            "settle_before": settled_before, "equalize": removed, "settle_after": settled_after,
            "equalized_snapshot": {"path": target, **snap}}


def main(argv):
    out = Path(argv[1])
    out.mkdir(parents=True, exist_ok=False)
    lr.ssh(f"mkdir -p {lr.REMOTE_ROOT}/{EQUALIZED_DIR} && test ! -e {lr.REMOTE_ROOT}/{EQUALIZED_DIR}/baseline "
           f"&& test ! -e {lr.REMOTE_ROOT}/{EQUALIZED_DIR}/candidate && echo fresh")
    records = [equalize_revision(rev) for rev in ("baseline", "candidate")]
    (out / "equalization.json").write_text(json.dumps(records, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
