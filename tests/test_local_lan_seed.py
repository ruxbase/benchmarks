"""TDD for the LOCAL_BARE_METAL_LAN seeding wrapper.

The wrapper reuses the official seed_ruxbase functions unchanged. The only local
difference is a longer setup window: the medium fixture (200,700 rows) needs about
50 minutes at the observed insertion rate, while the official CLI caps setup at 600 s.
Setup is not measured.
"""

import unittest

import local_lan_seed as ls
import seed_ruxbase


class SetupWindowTests(unittest.TestCase):
    def test_accepts_bounds_inclusive(self):
        self.assertEqual(ls.parse_setup_seconds("30"), 30)
        self.assertEqual(ls.parse_setup_seconds("3600"), 3600)

    def test_refuses_values_outside_the_local_window(self):
        for value in ("29", "3601", "0", "-5"):
            with self.subTest(value=value):
                with self.assertRaises(Exception):
                    ls.parse_setup_seconds(value)

    def test_refuses_non_integer_values(self):
        with self.assertRaises(Exception):
            ls.parse_setup_seconds("600s")


class ReuseTests(unittest.TestCase):
    def test_wrapper_reuses_the_official_seed_function_unchanged(self):
        self.assertIs(ls.seed_ruxbase, seed_ruxbase)

    def test_official_cli_cap_is_untouched(self):
        self.assertEqual(seed_ruxbase.BATCH, 25)


class ConfirmationTests(unittest.TestCase):
    def test_disposable_confirmation_is_required(self):
        self.assertEqual(ls.main(["--deployment", "/nonexistent", "--dataset", "/nonexistent", "--out", "/nonexistent"]), 2)


if __name__ == "__main__":
    unittest.main()
