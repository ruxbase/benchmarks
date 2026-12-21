import unittest

import lan_remote as remote


class EqualizeRuleTest(unittest.TestCase):
    def test_delete_matches_the_engine_retention_rule(self):
        sql = remote.DELETE_EXPIRED_CAPTURES
        self.assertIn("id LIKE 'rt.capture.%'", sql)
        self.assertIn("capture_expires_at <= clock_timestamp()", sql)

    def test_delete_never_touches_unarmed_or_unexpired_rows(self):
        sql = remote.DELETE_EXPIRED_CAPTURES
        self.assertNotIn("IS NULL", sql)
        self.assertNotIn("> clock_timestamp()", sql)

    def test_delete_output_is_parsed_to_a_count(self):
        match = remote.DELETED_PATTERN.search("DELETE 27279\n")
        self.assertEqual(int(match.group(1)), 27279)

    def test_unexpected_output_is_not_parsed(self):
        self.assertIsNone(remote.DELETED_PATTERN.search("ERROR: something\n"))


if __name__ == "__main__":
    unittest.main()
