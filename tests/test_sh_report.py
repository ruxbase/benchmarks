import csv
import hashlib
import io
import json
import pathlib
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "sh_data"))

import synthetic_run
from singlehost import charts, dashboard, redact, report
from singlehost.stats import NOT_MEASURED

HOSTILE = "</script><img src=x onerror=alert(1)>\u2028|`=1+1"


class RunCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = pathlib.Path(self.tmp.name) / "run"

    def make(self, **options):
        synthetic_run.write_run(self.run_dir, **{"repetitions": 3, "concurrency": (10, 50), **options})

    def edit(self, name, change):
        path = self.run_dir / name
        if name.endswith(".jsonl"):
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            change(rows)
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        else:
            value = json.loads(path.read_text())
            change(value)
            path.write_text(json.dumps(value))

    def rehash(self):
        path = self.run_dir / "SHA256SUMS"
        names = [line.partition("  ")[2] for line in path.read_text().splitlines()]
        path.write_text("".join(
            f"{hashlib.sha256((self.run_dir / n).read_bytes()).hexdigest()}  {n}\n" for n in names))

    def summary(self):
        return json.loads((self.run_dir / "summary.json").read_text())


class WriteTest(RunCase):
    def test_complete_run_produces_every_file_and_verifies(self):
        self.make()
        written = report.write_reports(self.run_dir)
        self.assertEqual(set(written["files"]), {*report.JSON_INPUTS, *report.LINE_INPUTS, *report.OUTPUTS, "SHA256SUMS"})
        self.assertEqual(written["redacted"], [])
        self.assertEqual(report.verify_run(self.run_dir), (True, []))

    def test_output_is_reproducible(self):
        self.make()
        report.write_reports(self.run_dir)
        first = (self.run_dir / "SHA256SUMS").read_text()
        report.write_reports(self.run_dir)
        self.assertEqual((self.run_dir / "SHA256SUMS").read_text(), first)

    def test_run_is_never_ranked_even_if_the_manifest_says_so(self):
        self.make()
        self.edit("manifest.json", lambda m: m.update(ranked_ready=True))
        report.write_reports(self.run_dir)
        self.assertIs(self.summary()["ranked_ready"], False)
        ok, problems = report.verify_run(self.run_dir)
        self.assertFalse(ok)
        self.assertIn("manifest.json: ranked_ready must be false", problems)

    def test_invalid_trials_are_counted_but_leave_the_medians(self):
        self.make()

        def fail(rows):
            rows[0].update(status="FAILED", reasons=["generator exited"])
        self.edit("measurements.jsonl", fail)
        report.write_reports(self.run_dir)
        cell = self.summary()["cells"][0]
        self.assertEqual((cell["trials"], cell["valid_trials"], cell["statuses"]), (3, 2, {"FAILED": 1, "VALID": 2}))
        self.assertEqual(cell["metrics"]["throughput"]["n"], 2)
        self.assertTrue(any("not valid" in w for w in self.summary()["warnings"]))

    def test_unmeasured_resources_never_become_zero(self):
        self.make()

        def blind(rows):
            for row in rows:
                row["services"] = {name: dict.fromkeys(values, NOT_MEASURED) for name, values in row["services"].items()}
                row.update(cpu_us_per_valid_op=NOT_MEASURED, generator_saturated=NOT_MEASURED)
        self.edit("resources.jsonl", blind)
        report.write_reports(self.run_dir)
        self.assertEqual(self.summary()["cells"][0]["metrics"]["app_memory_bytes"], NOT_MEASURED)
        self.assertIn("Not measured in this run", (self.run_dir / "charts" / "cpu.svg").read_text())
        self.assertIn("not measured", (self.run_dir / "report.md").read_text())
        self.assertTrue(report.verify_run(self.run_dir)[0])

    def test_a_run_whose_trials_all_failed_still_reports(self):
        self.make()

        def fail(rows):
            for row in rows:
                for name in report.COUNTS:
                    row.pop(name)
                row.update(status="TIMEOUT", valid_ops=NOT_MEASURED, elapsed_ns=NOT_MEASURED, latency=None, histogram=None)
                row.pop("realtime", None)
        self.edit("measurements.jsonl", fail)
        report.write_reports(self.run_dir)
        self.assertEqual(report.verify_run(self.run_dir), (True, []))

    def test_comparison_uses_the_planned_thresholds(self):
        self.make(arms=True)
        self.edit("manifest.json", lambda m: m.update(thresholds={"throughput_pct": 7, "latency_pct": 12}))
        report.write_reports(self.run_dir)
        comparison = self.summary()["comparison"]
        self.assertEqual(comparison["thresholds"], {"throughput_pct": 7, "latency_pct": 12})
        self.assertEqual(self.summary()["revisions"], {"baseline": "b" * 40, "candidate": "c" * 40})
        self.assertIn("baseline " + "b" * 40, (self.run_dir / "report.md").read_text())
        verdicts = {(c["scenario"], c["concurrency"]): c["verdict"] for c in comparison["cells"]}
        self.assertEqual(verdicts["list", 10], "REGRESSION")
        self.assertIn("not statistical proof", (self.run_dir / "report.md").read_text())
        self.assertTrue(report.verify_run(self.run_dir)[0])

    def test_malformed_evidence_is_refused(self):
        self.make()
        for name, text in (("measurements.jsonl", '{"trial_id": NaN}\n'), ("measurements.jsonl", '{"trial_id":"x"}\n'),
                           ("resources.jsonl", "[]\n")):
            path = self.run_dir / name
            original = path.read_text()
            path.write_text(text)
            with self.assertRaises(ValueError):
                report.write_reports(self.run_dir)
            path.write_text(original)


class CompareRevisionTest(unittest.TestCase):
    def test_per_arm_source_is_never_shown_as_none(self):
        from singlehost import report
        summary = {"source": {"baseline": {"revision": "a" * 40}, "candidate": {"revision": "b" * 40}}}
        self.assertEqual(report.revisions_of(summary, []),
                         {"baseline": "a" * 40, "candidate": "b" * 40})

    def test_single_source(self):
        from singlehost import report
        self.assertEqual(report.revisions_of({"source": {"revision": "c" * 40}}, []),
                         {"tested": "c" * 40})


class VerifyTest(RunCase):
    def broken(self, name, change):
        self.make()
        report.write_reports(self.run_dir)
        self.edit(name, change)
        self.rehash()
        ok, problems = report.verify_run(self.run_dir)
        self.assertFalse(ok)
        return " / ".join(problems)

    def test_changed_missing_and_extra_files_are_found(self):
        self.make()
        report.write_reports(self.run_dir)
        (self.run_dir / "report.md").write_text("changed")
        (self.run_dir / "charts" / "cpu.svg").unlink()
        (self.run_dir / "extra.txt").write_text("extra")
        problems = report.verify_run(self.run_dir)[1]
        self.assertIn("report.md: checksum mismatch", problems)
        self.assertIn("charts/cpu.svg: missing", problems)
        self.assertIn("extra.txt: not listed in SHA256SUMS", problems)

    def test_edited_summary_is_not_reproducible(self):
        problems = self.broken("summary.json", lambda s: s["cells"][0]["metrics"]["throughput"].update(median=1))
        self.assertIn("does not match the raw evidence", problems)

    def test_counts_that_do_not_add_up(self):
        problems = self.broken("measurements.jsonl", lambda rows: rows[0].update(attempted=rows[0]["attempted"] + 1))
        self.assertIn("operation counts do not add up", problems)

    def test_valid_status_with_incorrect_results(self):
        self.assertIn("marked VALID despite", self.broken(
            "measurements.jsonl", lambda rows: rows[0].update(semantic_failures=2)))

    def test_percentiles_must_come_from_the_histogram(self):
        self.assertIn("percentiles do not match", self.broken(
            "measurements.jsonl", lambda rows: rows[0]["latency"].update(p95_us=1)))

    def test_trial_ids_must_match_across_files(self):
        problems = self.broken("resources.jsonl", lambda rows: rows[0].update(trial_id="other"))
        self.assertIn("other: resources without a measurement", problems)
        self.assertIn("no resources row", problems)

    def test_resource_window_must_be_the_measured_window(self):
        self.assertIn("resource window differs", self.broken(
            "resources.jsonl", lambda rows: rows[0]["window"].update(start_unix_ms=1)))

    def test_unreadable_directory_is_a_problem_not_a_crash(self):
        ok, problems = report.verify_run(self.run_dir)
        self.assertFalse(ok)
        self.assertEqual(len(problems), 1)

    def test_symbolic_links_are_refused(self):
        self.make()
        report.write_reports(self.run_dir)
        (self.run_dir / "link").symlink_to("/etc/hosts")
        self.assertFalse(report.verify_run(self.run_dir)[0])


class InjectionTest(RunCase):
    def hostile(self):
        self.make(arms=False)

        def poison(rows):
            for row in rows[:3]:
                row["scenario"] = HOSTILE
                row["reasons"] = ["=cmd|' /C calc'!A0"]
        self.edit("measurements.jsonl", poison)
        self.edit("environment.json", lambda e: e.update(kernel_release=HOSTILE))
        self.edit("manifest.json", lambda m: m.update(profile=HOSTILE))
        report.write_reports(self.run_dir)

    def test_html_contains_no_injected_markup(self):
        self.hostile()
        html = (self.run_dir / "report.html").read_text()
        self.assertNotIn("<img", html)
        self.assertEqual(html.count("</script>"), 2)
        data = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)[1]
        self.assertFalse(set("<>&\u2028\u2029") & set(data))
        self.assertEqual(json.loads(data)["summary"]["environment"]["kernel_release"], HOSTILE)

    def test_svg_stays_well_formed_and_labelled(self):
        self.hostile()
        for name in report.CHARTS:
            text = (self.run_dir / "charts" / f"{name}.svg").read_text()
            root = ElementTree.fromstring(text)
            tags = [child.tag.rpartition("}")[2] for child in root]
            self.assertEqual(tags[:2], ["title", "desc"])
            self.assertNotIn("<img", text)

    def test_markdown_escapes_table_and_html_characters(self):
        self.hostile()
        text = (self.run_dir / "report.md").read_text()
        self.assertNotIn("<img", text)
        rows = [line for line in text.splitlines() if "onerror" in line and line.startswith("|") and "c10" not in line]
        self.assertTrue(rows)
        self.assertNotIn("`=1", text)

    def test_csv_text_cannot_start_a_formula(self):
        self.hostile()
        with (self.run_dir / "results.csv").open(newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertTrue(rows[0]["reasons"].startswith("'="))
        for value in ("=1", "+1", "-1", "@x", "\tx", " =1"):
            self.assertTrue(report.csv_field(value).startswith("'"))
        self.assertEqual(report.csv_field(-5), -5)

    def test_page_is_offline_and_locked_down(self):
        self.make()
        report.write_reports(self.run_dir)
        html = (self.run_dir / "report.html").read_text()
        self.assertIn("default-src &#x27;none&#x27;", html)
        self.assertNotIn("unsafe-inline", html)
        self.assertNotRegex(html, r"""(?i)(?:src|href)=["'](?:https?:)?//""")
        self.assertNotRegex(html, r"@import|\burl\(")
        self.assertNotRegex(html, r"innerHTML|outerHTML|document\.write|\beval\(")
        self.assertNotRegex(html, r'\sstyle="')
        self.assertIn("DIAGNOSTIC / NOT RANKED", html)

    def test_policy_hashes_match_the_inlined_code(self):
        self.make()
        report.write_reports(self.run_dir)
        html = (self.run_dir / "report.html").read_text()
        style = re.search(r"<style>(.*?)</style>", html, re.S)[1]
        script = re.findall(r"<script>(.*?)</script>", html, re.S)[0]
        for text in (style, script):
            self.assertIn(dashboard._hash(text)[1:-1], html)


class RedactionTest(RunCase):
    SECRETS = {
        "jwt": "token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl",
        "bearer": "Authorization: Bearer abcdefghijklmnop",
        "password": "password=hunter2secret",
        "quoted": '"admin_password": "hunter2secret"',
        "userinfo": "postgres://rux:hunter2secret@postgres:5432/x",
        "private address": "dial tcp 192.168.7.9:8090",
        "home": "/home/someone/ruxbase/results",
        "mac home": "/Users/someone/ruxbase",
        "account": "someone@example.org",
        "internal host": "bench01.internal refused",
        "ipv6": "dial fd00::1234 failed",
    }

    def test_each_kind_is_scrubbed_and_scrubbing_is_stable(self):
        for name, text in self.SECRETS.items():
            with self.subTest(name):
                clean = redact.scrub(text)
                for leaked in ("hunter2", "someone", "192.168", "eyJ", "abcdefgh", "bench01", "fd00"):
                    self.assertNotIn(leaked, clean)
                self.assertEqual(redact.scrub(clean), clean)
                self.assertEqual(redact.find(clean), [])

    def test_benchmark_values_are_left_alone(self):
        for text in ("pgvector/pgvector:0.8.7-pg18-trixie@sha256:" + "a" * 64, "127.0.0.1", "PostgreSQL 18.1",
                     "token_refresh", "auth_password", "GET /api/collections/posts/records 500", "12:30:45",
                     "http://app:8090/api", "/secrets/users.json", "rules_owner: PASS"):
            with self.subTest(text):
                self.assertEqual(redact.scrub(text), text)
                self.assertEqual(redact.find(text), [])
        value = {"auth_password": {"status": "PASS"}, "token_refresh": 3, "token_refresh_count": "x"}
        self.assertEqual(redact.scrub_value(value), value)
        self.assertEqual(redact.scrub_value({"auth_password": "PASS"}), {"auth_password": "PASS"})

    def test_values_under_secret_keys_are_replaced(self):
        self.assertEqual(redact.scrub_value({"a": [{"admin_password": "plain", "hostname": "box"}]}),
                         {"a": [{"admin_password": "<redacted>", "hostname": "<redacted>"}]})

    def test_local_host_name_is_replaced(self):
        self.assertEqual(redact.scrub("on Bench-Box now", {"bench-box"}), "on <redacted> now")

    def test_raw_evidence_is_scrubbed_in_place_before_reporting(self):
        self.make()
        self.edit("measurements.jsonl", lambda rows: rows[0].update(error_samples=list(self.SECRETS.values())))
        written = report.write_reports(self.run_dir)
        self.assertEqual(written["redacted"], ["measurements.jsonl"])
        for path in self.run_dir.rglob("*"):
            if path.is_file():
                self.assertNotIn("hunter2", path.read_text())
        self.assertEqual(report.verify_run(self.run_dir), (True, []))

    def test_unknown_file_with_a_secret_blocks_the_checksums(self):
        self.make()
        (self.run_dir / "stack.log").write_text(self.SECRETS["userinfo"])
        with self.assertRaises(redact.RedactionError) as caught:
            report.write_reports(self.run_dir)
        self.assertNotIn("hunter2", str(caught.exception))
        self.assertFalse((self.run_dir / "SHA256SUMS").exists())


class ChartTest(unittest.TestCase):
    def test_ticks_cover_the_highest_value_with_round_steps(self):
        self.assertEqual(charts.nice_ticks(9.3), [0, 2.5, 5.0, 7.5, 10.0])
        self.assertEqual(charts.nice_ticks(0), [0, 0.25])
        for value in (0.003, 1, 7, 99, 12345):
            self.assertGreaterEqual(charts.nice_ticks(value)[-1], value * 0.999)

    def test_numbers_are_compact(self):
        self.assertEqual([charts.number(v) for v in (0, 1284, 10000, 12900, 3_400_000, 0.1234)],
                         ["0", "1,284", "10K", "12.9K", "3.4M", "0.123"])


if __name__ == "__main__":
    unittest.main()
