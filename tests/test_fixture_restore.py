import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_restore as fr
import fixture_scan_driver as scan_driver


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FixtureRestoreTests(unittest.TestCase):
    def make_snapshot(self, root, payload=b"dump-bytes"):
        directory = root / "snap"
        directory.mkdir(mode=0o700)
        (directory / fr.DUMP_NAME).write_bytes(payload)
        record = {"dump": fr.DUMP_NAME, "sha256": fr.sha256_file(directory / fr.DUMP_NAME),
                  "bytes": len(payload)}
        (directory / "snapshot.json").write_text(json.dumps(record))
        return directory

    def test_digest_mismatch_refuses_before_any_docker_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = self.make_snapshot(Path(tmp))
            (directory / fr.DUMP_NAME).write_bytes(b"tampered")
            calls = []
            with patch.object(scan_driver, "compose_container", return_value="cid"):
                with self.assertRaises(ValueError):
                    fr.restore(Path(tmp), directory, manifest={}, runner=lambda args, **k: calls.append(args))
            self.assertEqual(calls, [])

    def test_restore_order_is_stop_restore_start_then_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = self.make_snapshot(Path(tmp))
            calls = []

            def runner(args, **kwargs):
                calls.append(args)
                if args[:3] == ["docker", "compose", "-f"] and "ps" in args:
                    return "app running \npostgres running healthy\n"
                return ""

            with patch.object(scan_driver, "compose_container", return_value="cid"), \
                    patch.object(scan_driver, "psql_stdin", return_value=lambda q: ""), \
                    patch.object(scan_driver, "scan_tables", return_value={"posts": {"rows": 1, "sha256": "x"}}):
                result = fr.restore(Path(tmp), directory, manifest={}, runner=runner)
            self.assertEqual(result["status"], "RESTORED_AND_SCAN_MATCHED")
            stop = next(i for i, c in enumerate(calls) if c[-2:] == ["stop", "app"])
            cp = next(i for i, c in enumerate(calls) if c[:2] == ["docker", "cp"])
            restore_idx = next(i for i, c in enumerate(calls) if "pg_restore" in " ".join(c))
            start = next(i for i, c in enumerate(calls) if c[-2:] == ["start", "app"])
            self.assertLess(stop, cp)
            self.assertLess(cp, restore_idx)
            self.assertLess(restore_idx, start)

    def test_wait_healthy_times_out_when_never_running(self):
        clock = FakeClock()
        with self.assertRaises(ValueError):
            fr.wait_healthy(Path("."), "app", runner=lambda args, **k: "app exited \n", clock=clock, sleep_seconds=10)


if __name__ == "__main__":
    unittest.main()
