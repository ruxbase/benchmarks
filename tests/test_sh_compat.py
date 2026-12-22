"""The contract fingerprint decides whether another revision may reuse seeded data."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from singlehost import compat, database
from singlehost.topology import Variant


def collection(secret="s1", rule="x", created="2026-01-01"):
    return {"name": "users", "created": created, "updated": created, "listRule": rule,
            "options": {"authToken": {"secret": secret, "duration": 60}}}


class Fingerprint(unittest.TestCase):
    def digest(self, *, schema="s", migrations=("a.go",), collections=(collection(),)):
        output = "\n".join(["::migrations", *(json.dumps({"file": f}) for f in migrations),
                            "::collections", *(json.dumps(c) for c in collections)])
        stack = type("S", (), {"psql": lambda self, sql, **k: output})()
        with patch.object(database, "schema_digest", return_value=schema):
            return compat.read_contract(stack)

    def test_random_secrets_and_timestamps_do_not_change_it(self):
        self.assertEqual(self.digest(),
                         self.digest(collections=(collection("s2", created="2027-01-01"),)))

    def test_schema_migrations_and_rules_change_it(self):
        base = self.digest()
        for other in (self.digest(schema="t"), self.digest(migrations=("a.go", "b.go")),
                      self.digest(collections=(collection(rule="y"),))):
            self.assertNotEqual(base, other)

    def test_an_unreadable_install_is_refused(self):
        with self.assertRaises(compat.CompatibilityError):
            self.digest(migrations=())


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
