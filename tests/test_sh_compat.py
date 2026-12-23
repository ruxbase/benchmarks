"""The contract fingerprint decides whether another revision may reuse seeded data."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from singlehost import compat, database
from singlehost.topology import Variant


def rows(secret="s" * 50, rule="x", created="2026-01-01 10:00:00", setting=False,
         cost="10", extra=()):
    settings = json.dumps({"rateLimits": {"enabled": setting}})
    applied = 1797973752831920 if created < "2027" else 1829509752831999
    return [("public._migrations", {"file": "a.go", "applied": applied}),
            ("public._collections", {"name": "users", "listRule": rule, "created": created,
                                     "options": {"secret": secret}}),
            ("public._params", {"id": "settings", "value": settings}),
            ("public.bench_users", {"username": "u", "password": f"$2a${cost}$" + secret}), *extra]


class Fingerprint(unittest.TestCase):
    def digest(self, found=None, *, schema="s", image="pg@sha256:1"):
        stack = type("S", (), {"settings": {"postgres_image": image}})()
        with patch.object(database, "schema_digest", return_value=schema), \
                patch.object(database, "table_rows", return_value=found or rows()):
            return compat.read_contract(stack)

    def test_random_values_and_timestamps_do_not_change_it(self):
        self.assertEqual(self.digest(),
                         self.digest(rows("t" * 50, created="2027-03-04 11:00:00")))

    def test_schema_rules_settings_hash_cost_and_derived_rows_change_it(self):
        base = self.digest()
        audit = (("public._outbox", {"topic": "record.created"}),)
        for other in (self.digest(schema="t"), self.digest(image="pg@sha256:2"),
                      self.digest(rows(rule="y")), self.digest(rows(setting=True)),
                      self.digest(rows(cost="12")), self.digest(rows(extra=audit))):
            self.assertNotEqual(base, other)

    def test_long_names_and_large_limits_in_the_settings_are_not_blurred(self):
        def settings(value):
            return rows() + [("public._params", {"id": "settings", "value": json.dumps(value)})]
        self.assertNotEqual(self.digest(settings({"region": "Europe-West-Region"})),
                            self.digest(settings({"region": "Asia-SouthEast-Region"})))
        self.assertNotEqual(self.digest(settings({"maxBytes": 2 * 10 ** 9})),
                            self.digest(settings({"maxBytes": 5 * 10 ** 9})))

    def test_other_seeding_code_changes_it(self):
        base = self.digest()
        with patch.object(compat, "seeding_code_digest", return_value="other"):
            self.assertNotEqual(base, self.digest())

    def test_an_unreadable_install_is_refused(self):
        with self.assertRaises(compat.CompatibilityError):
            self.digest(rows()[1:])


class Cached(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.source = {"revision": "a" * 40, "tree": "b" * 40}

    def test_a_revision_is_probed_once_per_postgres_image(self):
        with patch.object(compat, "probe", return_value="f" * 64) as probe:
            for image in ("pg@sha256:1", "pg@sha256:1", "pg@sha256:2"):
                stack = type("S", (), {"settings": {"postgres_image": image}})()
                self.assertEqual(compat.fingerprint(stack, Variant("app"), self.source,
                                                    self.home), "f" * 64)
        self.assertEqual(probe.call_count, 2)


if __name__ == "__main__":
    unittest.main()
