import copy
import json
from pathlib import Path
import subprocess
import tempfile
import os
import unittest
from unittest.mock import patch
import bench


class PlanTest(unittest.TestCase):
    def test_default_standard(self):
        p = bench.plan('standard')
        self.assertEqual(p['total_seconds'], 1320)
        self.assertEqual(p['dataset_rows'], 100000)
        self.assertEqual(p['status'], 'PLAN_ONLY')

    def test_competitive(self):
        p = bench.plan('competitive')
        self.assertEqual(p['total_seconds'], 5280)
        self.assertEqual(p['cap_seconds'], 7200)
        self.assertEqual(p['platforms'], list(bench.RANKED))

    def test_quick(self):
        self.assertEqual(bench.plan('quick')['total_seconds'], 240)

    def test_invalid_platforms(self):
        for platforms in ([], ['pocketbase'], ['postgresql'], ['ruxbase', 'ruxbase']):
            with self.subTest(platforms=platforms), self.assertRaises(ValueError):
                bench.plan('competitive', platforms)

    def test_standard_one_only(self):
        with self.assertRaises(ValueError):
            bench.plan('standard', ['ruxbase', 'supabase'])

    def test_cap_rejects(self):
        cfg = bench.load_profiles()
        cfg['modes']['competitive']['cap_seconds'] = 1
        with patch.object(bench, 'load_profiles', return_value=cfg), self.assertRaises(ValueError):
            bench.plan('competitive')


class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.f = {'platform': 'ruxbase', 'origin': 'http://127.0.0.1:8090', 'path': '/api/posts/abc', 'expected_path': ['id'], 'expected_id': 'abc', 'headers': {'Authorization': {'env': 'BENCH_TOKEN', 'prefix': 'Bearer '}}}
        self.env = patch.dict(os.environ, {'BENCH_TOKEN': 'test-fixture-token'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_valid(self):
        self.assertEqual(bench.validate_fixture(self.f), self.f)

    def test_bad_origin(self):
        for origin in ['http://example.org', 'http://a@localhost', 'http://localhost/abc', 'http://localhost?x=1', 'http://localhost\\evil', 'http://localhost:0']:
            f = dict(self.f, origin=origin)
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                bench.validate_fixture(f)

    def test_remote_tls(self):
        with self.assertRaises(ValueError):
            bench.validate_fixture(dict(self.f, origin='http://example.org'), True)
        self.assertEqual(bench.validate_fixture(dict(self.f, origin='https://example.org'), True)['origin'], 'https://example.org')

    def test_bad_path(self):
        for path in ['//other.test/path', 'https://other.test/path', '/a?token=x', '/%2f', '/a\\b']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                bench.validate_fixture(dict(self.f, path=path))

    def test_missing_token(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            bench.validate_fixture(self.f)

    def test_unsafe_headers(self):
        f = copy.deepcopy(self.f)
        f['headers']['X-Appwrite-Key'] = {'env': 'BENCH_TOKEN', 'prefix': ''}
        with self.assertRaises(ValueError):
            bench.validate_fixture(f)

    def test_api_key_only(self):
        with self.assertRaises(ValueError):
            bench.validate_fixture(dict(self.f, headers={'apikey': {'env': 'BENCH_TOKEN', 'prefix': ''}}))

    def test_placeholder(self):
        with self.assertRaises(ValueError):
            bench.validate_fixture(dict(self.f, expected_id='replace_with_seeded_id'))

    def test_confirmation_before_read(self):
        with self.assertRaisesRegex(ValueError, 'confirm-disposable'):
            bench.smoke('nonexistent', False)

    def test_smoke_result_and_secret_handling(self):
        for valid, expected in [(150, 0), (149, 1)]:
            with self.subTest(valid=valid), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                fixture = root / 'fixture.json'
                fixture.write_text(json.dumps(self.f))
                def fake_run(args, **kwargs):
                    self.assertEqual(kwargs['timeout'], 45)
                    self.assertNotIn('test-fixture-token', str(args))
                    env = kwargs['env']
                    self.assertEqual(env['BENCH_TOKEN'], 'test-fixture-token')
                    Path(env['BENCH_SUMMARY_PATH']).write_text(json.dumps({'valid_reads': valid, 'invalid_reads': 0, 'dropped_iterations': 0}))
                    return subprocess.CompletedProcess(args, 0)
                with patch.object(bench, 'ROOT', root), patch.object(bench.shutil, 'which', return_value='/mock/k6'), patch.object(bench.subprocess, 'run', side_effect=fake_run):
                    self.assertEqual(bench.smoke(fixture, True), expected)
                status = next((root / 'results').glob('*/status.json')).read_text()
                self.assertNotIn('test-fixture-token', status)

    def test_smoke_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fixture = root / 'fixture.json'
            fixture.write_text(json.dumps(self.f))
            with patch.object(bench, 'ROOT', root), patch.object(bench.shutil, 'which', return_value='/mock/k6'), patch.object(bench.subprocess, 'run', side_effect=subprocess.TimeoutExpired('k6', 45)):
                self.assertEqual(bench.smoke(fixture, True), 1)
            status = json.loads(next((root / 'results').glob('*/status.json')).read_text())
            self.assertEqual(status['status'], 'TIMEOUT')


if __name__ == '__main__':
    unittest.main()
