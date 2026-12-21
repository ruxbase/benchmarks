import json
import tempfile
import unittest
from pathlib import Path

import dataset
import fixture_scan_driver as driver


def canonical_lines(table, manifest):
    return [json.dumps(row, sort_keys=True) for row in dataset.rows(table, manifest["post_count"], manifest["seed"])]


class FixtureScanDriverTests(unittest.TestCase):
    def test_query_selects_only_canonical_columns_in_id_order(self):
        query = driver.table_query("users", ["id", "email"])
        self.assertEqual(query, "SELECT row_to_json(q) FROM (SELECT id,email FROM public.bench_users ORDER BY id) q;")

    def test_scan_accepts_canonical_rows_and_refuses_a_changed_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            dataset.generate(Path(tmp) / "fx", "small", 42)
            manifest = dataset.verify(Path(tmp) / "fx")

            def honest(query):
                table = query.split("public.bench_")[1].split(" ")[0]
                return "\n".join(canonical_lines(table, manifest)) + "\n"

            result = driver.scan_tables(honest, manifest)
            self.assertEqual(result["posts"]["rows"], manifest["tables"]["posts"]["rows"])

            def tampered(query):
                table = query.split("public.bench_")[1].split(" ")[0]
                lines = canonical_lines(table, manifest)
                if table == "posts":
                    lines[0] = lines[0].replace('"n": ', '"n": 999999')
                return "\n".join(lines) + "\n"

            with self.assertRaises(ValueError):
                driver.scan_tables(tampered, manifest)


if __name__ == "__main__":
    unittest.main()
