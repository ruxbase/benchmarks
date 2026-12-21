import unittest
from unittest.mock import patch

import build_provenance as p
import seed_ruxbase as seed

CID = "a" * 64
PIN = "b" * 40
BINARY_LINE = "c" * 64 + "  /usr/local/bin/ruxbase\n"


def observed(started="2026-12-21T10:00:00.000000000Z", image="sha256:" + "d" * 64, revision=PIN):
    responses = {
        "ps": CID,
        "{{.Image}}": image,
        "{{.State.StartedAt}}": started,
        "org.opencontainers.image.revision": revision,
        "sha256sum": BINARY_LINE,
    }

    def fake(args, timeout=20, cwd=None):
        joined = " ".join(args)
        for key, value in responses.items():
            if key in joined:
                return value
        raise AssertionError(joined)
    return fake


class LocalGenerationBindingTest(unittest.TestCase):
    def test_observation_binds_pinned_revision_and_generation(self):
        with patch.object(p, "is_hosted", return_value=False), \
             patch.object(p, "cmd", side_effect=observed()), \
             patch.object(p.sources, "load_lock", return_value={"platforms": {"ruxbase": {"commit": PIN}}}):
            record = p.local_observation("/tmp")
        self.assertEqual(record["source_commit"], PIN)
        self.assertEqual(record["binary_sha256"], "c" * 64)
        self.assertEqual(record["container_id"], CID)

    def test_wrong_revision_is_refused(self):
        with patch.object(p, "is_hosted", return_value=False), \
             patch.object(p, "cmd", side_effect=observed(revision="e" * 40)), \
             patch.object(p.sources, "load_lock", return_value={"platforms": {"ruxbase": {"commit": PIN}}}):
            with self.assertRaisesRegex(ValueError, "pinned source"):
                p.local_observation("/tmp")

    def test_hosted_runner_cannot_use_local_observation(self):
        with patch.object(p, "is_hosted", return_value=True):
            with self.assertRaisesRegex(ValueError, "authorized local diagnostics"):
                p.local_observation("/tmp")

    def test_restart_between_observations_is_refused(self):
        before = {"container_id": CID, "image_id": "x", "binary_sha256": "c" * 64,
                  "source_commit": PIN, "started_at": "2026-12-21T10:00:00Z"}
        after = dict(before, started_at="2026-12-21T10:05:00Z")
        with self.assertRaisesRegex(ValueError, "generation changed"):
            p.check_generation(before, after)
        p.check_generation(before, dict(before))


class MediumSetupBudgetTest(unittest.TestCase):
    def test_default_is_canonical_2700(self):
        self.assertEqual(seed.medium_setup_budget(None, hosted=True), 2700)
        self.assertEqual(seed.medium_setup_budget(None, hosted=False), 2700)

    def test_extended_budget_is_bounded_and_local_only(self):
        self.assertEqual(seed.medium_setup_budget(10800, hosted=False), 10800)
        for bad in (2699, 10801):
            with self.subTest(bad=bad), self.assertRaisesRegex(seed.SeedError, "out of bounds"):
                seed.medium_setup_budget(bad, hosted=False)
        with self.assertRaisesRegex(seed.SeedError, "authorized local diagnostics"):
            seed.medium_setup_budget(10800, hosted=True)
