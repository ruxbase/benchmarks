import json
import os
import tempfile
import unittest
from pathlib import Path

import lan_config

EXAMPLE = Path(__file__).with_name("lan_config.example.json")


class LanConfigTest(unittest.TestCase):
    def write(self, data):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(data, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_example_configuration_loads(self):
        self.assertEqual(lan_config.load(EXAMPLE)["projects"]["candidate"], "rbbench-000000000002")

    def test_missing_file_is_refused_before_any_host_is_touched(self):
        with self.assertRaisesRegex(lan_config.ConfigError, "RUXBASE_LAN_CONFIG"):
            lan_config.load("/nonexistent/lan.json")

    def test_missing_key_is_named(self):
        data = json.loads(EXAMPLE.read_text())
        del data["origin"]
        with self.assertRaisesRegex(lan_config.ConfigError, "origin"):
            lan_config.load(self.write(data))

    def test_revision_tables_must_name_both_revisions(self):
        data = json.loads(EXAMPLE.read_text())
        del data["app_containers"]["candidate"]
        with self.assertRaisesRegex(lan_config.ConfigError, "app_containers"):
            lan_config.load(self.write(data))


if __name__ == "__main__":
    unittest.main()
