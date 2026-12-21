"""LAN-compatible EX-02 fixture verification: pre-trial and post-trial persisted-state scans.

A receipt is built only from a native scan that actually ran (scan_tables output). Nothing here
fabricates a scan. The pair validator enforces the EX-02 rules: the pre scan is observed before
the measured window, the post scan after it, both are bound to the same trial and deployment
project and manifest, and the post digests equal the state the trial should have produced.
"""

SLACK_MS = 1000  # one-second truncation slack on observation timestamps
RESTORE_OK = "RESTORED_AND_SCAN_MATCHED"


class Ex02Error(ValueError):
    pass


def build_receipt(*, phase, trial_id, project, manifest_sha256, tables, observed_unix_ms):
    """Receipt for one native scan. tables: {table: {"rows": int, "sha256": str}} from scan_tables."""
    if phase not in ("pre", "post"):
        raise Ex02Error("phase must be pre or post")
    return {"phase": phase, "trial_id": trial_id, "project": project,
            "manifest_sha256": manifest_sha256, "observed_unix_ms": observed_unix_ms,
            "tables": {name: {"rows": v["rows"], "sha256": v["sha256"]} for name, v in tables.items()}}


REQUIRED_SCAN_FIELDS = ("observed_unix_ms", "manifest_sha256", "project", "container",
                        "image_revision", "tables")


def receipt_from_scan(scan, *, trial_id, phase):
    """Bind a raw native scan (from the SUT) to a trial, phase and runtime generation."""
    for field in REQUIRED_SCAN_FIELDS:
        if field not in scan:
            raise Ex02Error(f"scan is missing {field}")
    receipt = build_receipt(phase=phase, trial_id=trial_id, project=scan["project"],
                            manifest_sha256=scan["manifest_sha256"], tables=scan["tables"],
                            observed_unix_ms=scan["observed_unix_ms"])
    receipt["container"] = scan["container"]
    receipt["image_revision"] = scan["image_revision"]
    return receipt


def _digests(receipt):
    return {name: v["sha256"] for name, v in receipt["tables"].items()}


def validate_pair(pre, post, window, *, expected_post):
    """Raise Ex02Error unless the pre and post scans prove the trial's persisted state."""
    if post is None:
        raise Ex02Error("post-trial scan is missing; EX-02 post evidence cannot be assumed")
    if pre["observed_unix_ms"] > window["start_unix_ms"] + SLACK_MS:
        raise Ex02Error("pre-trial scan is not pre-trial (observed inside or after the window)")
    if post["observed_unix_ms"] < window["end_unix_ms"] - SLACK_MS:
        raise Ex02Error("post-trial scan is pre-generated (observed before the window ended)")
    if post["observed_unix_ms"] <= pre["observed_unix_ms"]:
        raise Ex02Error("post-trial scan is not independent of the pre-trial scan")
    if pre["trial_id"] != post["trial_id"]:
        raise Ex02Error("scans belong to a different trial")
    if pre["project"] != post["project"]:
        raise Ex02Error("scans were taken from a different deployment")
    if (pre.get("container"), pre.get("image_revision")) != (post.get("container"), post.get("image_revision")):
        raise Ex02Error("runtime generation changed between the pre and post scans")
    if pre["manifest_sha256"] != post["manifest_sha256"]:
        raise Ex02Error("scans do not share the same fixture manifest")
    actual = _digests(post)
    if set(actual) != set(expected_post):
        raise Ex02Error("post scan does not cover the canonical tables")
    for name in sorted(expected_post):
        if actual[name] != expected_post[name]:
            raise Ex02Error(f"post-trial digest mismatch for {name}")


def historical_status(restore_record, post=None):
    """Classify a historical trial's EX-02 evidence without inventing any missing scan."""
    if restore_record.get("status") != RESTORE_OK:
        return "FAILED"
    if post is None:
        return "PRE_STATUS_ONLY_NO_DIGESTS"
    return "PRE_AND_POST_PRESENT"


def evaluate_trial(pre_scan, post_scan, trial_id, window, expected_post):
    """Verdict for one trial. Never raises: a failed check is recorded with its reason."""
    try:
        pre = receipt_from_scan(pre_scan, trial_id=trial_id, phase="pre")
        post = None if post_scan is None else receipt_from_scan(post_scan, trial_id=trial_id, phase="post")
        if _digests(pre) != expected_post:
            raise Ex02Error("pre-trial digest mismatch against the fixture manifest")
        validate_pair(pre, post, window, expected_post=expected_post)
    except Ex02Error as exc:
        return {"status": "EX02_FAIL", "reason": str(exc)}
    return {"status": "EX02_PASS", "reason": None}
