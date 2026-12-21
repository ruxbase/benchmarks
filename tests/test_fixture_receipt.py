import json
import tempfile
import unittest
from pathlib import Path

import exploratory_trial as et
import fixture_receipt as fr
from test_exploratory_trial import medium_manifest, RUXBASE_PROBES

TRIAL_ID = "a" * 32
PLATFORM = "ruxbase"
DEPLOYMENT = "rbbench-abcdef012345"
PRE_OBSERVED = 1797362000
POST_OBSERVED = 1797362200


def matching_scan(manifest):
    return {table: dict(value) for table, value in manifest["tables"].items()}


class FixtureReceiptTests(unittest.TestCase):
    def test_pre_receipt_from_matching_scan_passes_consumer(self):
        # Arrange
        manifest = medium_manifest()
        # Act
        receipt = fr.build_receipt(matching_scan(manifest), manifest, platform=PLATFORM,
                                   trial_id=TRIAL_ID, deployment_id=DEPLOYMENT,
                                   observed_unix=PRE_OBSERVED, phase="pre",
                                   probes=dict(RUXBASE_PROBES))
        # Assert
        self.assertEqual(receipt["status"], "DIAGNOSTIC_PASS")
        self.assertIs(receipt["ranked_ready"], False)
        info = et.validate_fixture_verification_pre(receipt, manifest, PLATFORM, TRIAL_ID)
        self.assertEqual(info["verified_rows"], 200700)

    def test_post_receipt_from_matching_scan_passes_consumer(self):
        manifest = medium_manifest()
        receipt = fr.build_receipt(matching_scan(manifest), manifest, platform=PLATFORM,
                                   trial_id=TRIAL_ID, deployment_id=DEPLOYMENT,
                                   observed_unix=POST_OBSERVED, phase="post", probes=None)
        info = et.validate_fixture_verification_post(receipt, manifest, PLATFORM, TRIAL_ID)
        self.assertEqual(info["phase"], "post")
        self.assertEqual(receipt["persisted_after"], manifest["tables"])

    def test_mismatched_scan_is_refused(self):
        manifest = medium_manifest()
        scan = matching_scan(manifest)
        scan["posts"] = {"rows": scan["posts"]["rows"], "sha256": "0" * 64}
        with self.assertRaises(ValueError):
            fr.build_receipt(scan, manifest, platform=PLATFORM, trial_id=TRIAL_ID,
                             deployment_id=DEPLOYMENT, observed_unix=PRE_OBSERVED,
                             phase="pre", probes=dict(RUXBASE_PROBES))

    def test_pre_receipt_without_authorization_probes_is_refused(self):
        manifest = medium_manifest()
        with self.assertRaises(ValueError):
            fr.build_receipt(matching_scan(manifest), manifest, platform=PLATFORM,
                             trial_id=TRIAL_ID, deployment_id=DEPLOYMENT,
                             observed_unix=PRE_OBSERVED, phase="pre", probes={})

    def test_unknown_phase_and_bad_clock_are_refused(self):
        manifest = medium_manifest()
        scan = matching_scan(manifest)
        with self.assertRaises(ValueError):
            fr.build_receipt(scan, manifest, platform=PLATFORM, trial_id=TRIAL_ID,
                             deployment_id=DEPLOYMENT, observed_unix=PRE_OBSERVED,
                             phase="during", probes=None)
        with self.assertRaises(ValueError):
            fr.build_receipt(scan, manifest, platform=PLATFORM, trial_id=TRIAL_ID,
                             deployment_id=DEPLOYMENT, observed_unix=0,
                             phase="post", probes=None)

    def test_write_is_exclusive_and_owner_only(self):
        manifest = medium_manifest()
        receipt = fr.build_receipt(matching_scan(manifest), manifest, platform=PLATFORM,
                                   trial_id=TRIAL_ID, deployment_id=DEPLOYMENT,
                                   observed_unix=PRE_OBSERVED, phase="pre",
                                   probes=dict(RUXBASE_PROBES))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "fixture-verification-pre.json"
            fr.write_receipt(target, receipt)
            self.assertEqual(json.loads(target.read_text())["trial_id"], TRIAL_ID)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                fr.write_receipt(target, receipt)


if __name__ == "__main__":
    unittest.main()
