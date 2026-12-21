import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import exploratory_trial as et
import fixture_receipt as fr
from test_exploratory_trial import medium_manifest, RUXBASE_PROBES

TRIAL_ID = "b" * 32
DEPLOYMENT = "rbbench-abcdef012345"


def scan_file(root, tables):
    path = root / "scan.json"
    path.write_text(json.dumps({"tables": tables}))
    return str(path)


class FixtureReceiptCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manifest = medium_manifest()
        self.patch = patch.object(fr.dataset, "verify", return_value=self.manifest)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def seed_receipt(self, probes):
        path = self.root / "seed.json"
        path.write_text(json.dumps({"probes": probes}))
        return str(path)

    def argv(self, phase, scan, out, seed=None):
        base = ["--phase", phase, "--scan", scan, "--dataset", str(self.root), "--platform", "ruxbase",
                "--trial-id", TRIAL_ID, "--deployment-id", DEPLOYMENT, "--observed-unix", "1797362000", "--out", out]
        return base + (["--seed-receipt", seed] if seed else [])

    def test_pre_receipt_written_and_accepted_by_consumer(self):
        out = str(self.root / "pre.json")
        scan = scan_file(self.root, {t: dict(v) for t, v in self.manifest["tables"].items()})
        rc = fr.main(self.argv("pre", scan, out, self.seed_receipt(dict(RUXBASE_PROBES))))
        self.assertEqual(rc, 0)
        receipt = json.loads(Path(out).read_text())
        info = et.validate_fixture_verification_pre(receipt, self.manifest, "ruxbase", TRIAL_ID)
        self.assertEqual(info["verified_rows"], 200700)

    def test_refuses_scan_that_differs_from_canonical_manifest(self):
        tables = {t: dict(v) for t, v in self.manifest["tables"].items()}
        tables["posts"]["sha256"] = "0" * 64
        out = str(self.root / "bad.json")
        rc = fr.main(self.argv("pre", scan_file(self.root, tables), out, self.seed_receipt(dict(RUXBASE_PROBES))))
        self.assertEqual(rc, 2)
        self.assertFalse(Path(out).exists())

    def test_refuses_probe_set_that_differs_from_expected(self):
        probes = dict(RUXBASE_PROBES, own_read=1)
        out = str(self.root / "probes.json")
        scan = scan_file(self.root, {t: dict(v) for t, v in self.manifest["tables"].items()})
        self.assertEqual(fr.main(self.argv("pre", scan, out, self.seed_receipt(probes))), 2)

    def test_pre_requires_seed_receipt(self):
        out = str(self.root / "noseed.json")
        scan = scan_file(self.root, {t: dict(v) for t, v in self.manifest["tables"].items()})
        self.assertEqual(fr.main(self.argv("pre", scan, out)), 2)

    def test_never_overwrites_an_earlier_receipt(self):
        out = str(self.root / "once.json")
        scan = scan_file(self.root, {t: dict(v) for t, v in self.manifest["tables"].items()})
        seed = self.seed_receipt(dict(RUXBASE_PROBES))
        self.assertEqual(fr.main(self.argv("pre", scan, out, seed)), 0)
        self.assertEqual(fr.main(self.argv("pre", scan, out, seed)), 2)


if __name__ == "__main__":
    unittest.main()
