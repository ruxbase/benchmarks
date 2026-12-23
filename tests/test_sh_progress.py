import io
import unittest

from singlehost import progress


class Printer(unittest.TestCase):
    def test_lines_are_throttled_and_the_last_one_is_always_shown(self):
        now, out = [0.0], io.StringIO()
        report = progress.printer(out, lambda: now[0])
        for second, done in ((0, 0), (1, 100), (6, 600), (7, 1000)):
            now[0] = float(second)
            report("posts", done, 1000)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("600/1000 records, 6 s, 100/s, about 4 s left", lines[1])
        self.assertTrue(lines[-1].startswith("posts: 1000/1000"))

    def test_a_repeated_report_is_printed_once_and_no_rate_is_guessed(self):
        now, out = [0.0], io.StringIO()
        report = progress.printer(out, lambda: now[0])
        report("posts", 1000, 1000)
        report("posts", 1000, 1000)
        self.assertEqual(out.getvalue(), "posts: 1000/1000 records, 0 s\n")


if __name__ == "__main__":
    unittest.main()
