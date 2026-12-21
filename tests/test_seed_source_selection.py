import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import seed_ruxbase as seed
import sources

BASELINE_LOCK = sources.ROOT / "configs/vps-diagnostic/ruxbase-baseline.lock.json"
BASELINE = "8039d91a541a6ab12f137faba121420e360b11b1"
BASELINE_TREE = "25031b047706e6cb19bbd5167429d55dcd8f2ba4"


def write_prepared(directory, commit, tree):
    compose = json.dumps({"name": "rbbench-abcdef012345", "services": {}}).encode()
    (directory / "compose.json").write_bytes(compose)
    receipt = {"status": "PREPARED_NOT_STARTED", "purpose": "LOCAL_DIAGNOSTIC_ONLY",
               "platform": "ruxbase", "ranked_ready": False, "source_commit": commit,
               "source_tree": tree, "compose_sha256": hashlib.sha256(compose).hexdigest(),
               "project": "rbbench-abcdef012345", "origin": "http://127.0.0.1:18090"}
    (directory / "receipt.json").write_text(json.dumps(receipt))


class SeedSourceSelectionTests(unittest.TestCase):
    def test_default_canonical_pin_refuses_campaign_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp).resolve()
            write_prepared(d, BASELINE, BASELINE_TREE)
            with self.assertRaisesRegex(seed.SeedError, "source identity mismatch"):
                seed.deployment_origin(d)

    def test_selected_lock_passes_source_identity_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp).resolve()
            write_prepared(d, BASELINE, BASELINE_TREE)
            with self.assertRaises(seed.SeedError) as ctx:
                seed.deployment_origin(d, BASELINE_LOCK)
            self.assertNotIn("source identity mismatch", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
