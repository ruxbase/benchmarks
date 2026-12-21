import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import vps_medium_authorization as vma
import live_fixture_scan as lfs

GOOD_ENV = {vma.ENV_FLAG: "owner-2026-12-21-medium-seed-only"}
PROJECT = "rbbench-000000000003"


SYNTHETIC_IDENTITY = {
    "role": "sut", "hostname": "test-host", "machine_id": "a" * 32,
    "authorization_scope": "medium-seed-only", "authorization_marker": "owner-2026-12-21-medium-seed-only",
    "slice": {"cpu.max": "500000 100000", "memory.max": "6442450944", "memory.swap.max": "0"},
}


def identity():
    return dict(SYNTHETIC_IDENTITY, slice=dict(SYNTHETIC_IDENTITY["slice"]))


def facts(**overrides):
    base = {"machine_id": identity()["machine_id"], "slice": dict(identity()["slice"]), "project": "rbbench-000000000003"}
    base.update(overrides)
    return base


def _must_not_read_host():
    raise AssertionError("host must not be read before the marker check")


class VpsMediumAuthorizationTests(unittest.TestCase):
    def test_positive_pinned_host_with_marker_and_slice_is_allowed(self):
        vma.check(GOOD_ENV, False, facts(), identity(), project=PROJECT)

    def test_refuses_without_explicit_marker(self):
        for env in ({}, {vma.ENV_FLAG: ""}, {vma.ENV_FLAG: "yes"}, {vma.ENV_FLAG: "owner-2026-12-21-medium-seed-only "}):
            with self.assertRaises(ValueError):
                vma.check(env, False, facts(), identity(), project=PROJECT)

    def test_refuses_other_host_identity(self):
        with self.assertRaises(ValueError):
            vma.check(GOOD_ENV, False, facts(machine_id="0" * 32), identity(), project=PROJECT)

    def test_refuses_slice_that_is_not_the_verified_envelope(self):
        for name, value in (("memory.swap.max", "2147483648"), ("cpu.max", "300000 100000"), ("memory.max", "8589934592")):
            bad = facts()
            bad["slice"][name] = value
            with self.assertRaises(ValueError):
                vma.check(GOOD_ENV, False, bad, identity(), project=PROJECT)

    def test_refuses_shared_timing_envelope(self):
        with self.assertRaises(ValueError):
            vma.check(GOOD_ENV, True, facts(), identity(), project=PROJECT)

    def test_refuses_project_missing_or_non_disposable(self):
        for project in (None, "", "rbbench-XYZ", "production-ruxbase"):
            with self.assertRaises(ValueError):
                vma.check(GOOD_ENV, False, facts(), identity(), project=project)

    def test_github_variables_do_not_substitute_for_host_identity(self):
        spoofed = dict(GOOD_ENV, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted")
        with self.assertRaises(ValueError):
            vma.check(dict(spoofed, **{vma.ENV_FLAG: ""}), False, facts(machine_id="0" * 32), identity(), project=PROJECT)

    def test_missing_marker_is_refused_before_host_facts_are_read(self):
        with self.assertRaises(ValueError):
                vma.check({}, False, _must_not_read_host, identity(), project=PROJECT)


class GuardMediumVpsTests(unittest.TestCase):
    def test_guard_allows_vps_path_only_with_authorization(self):
        env = dict(GOOD_ENV)
        with patch.dict("os.environ", env, clear=True), patch.object(vma, "load_identity", return_value=identity()):
            lfs.guard_medium(False, project=PROJECT, vps_facts=facts())

    def test_guard_refuses_vps_path_without_project(self):
        with patch.dict("os.environ", GOOD_ENV, clear=True), patch.object(vma, "load_identity", return_value=identity()):
            with self.assertRaises(ValueError):
                lfs.guard_medium(False, vps_facts=facts())

    def test_guard_refuses_vps_path_without_authorization(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                lfs.guard_medium(False)

    def test_guard_refuses_shared_envelope_even_with_authorization(self):
        with patch.dict("os.environ", GOOD_ENV, clear=True), patch.object(vma, "load_identity", return_value=identity()):
            with self.assertRaises(ValueError):
                lfs.guard_medium(True, project=PROJECT, vps_facts=facts())


if __name__ == "__main__":
    unittest.main()
