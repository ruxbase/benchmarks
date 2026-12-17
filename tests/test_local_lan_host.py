"""SUT-side credential acquisition must follow the endpoint binding: loopback for the tunnel, the LAN address for LAN."""
import argparse
import unittest

import local_lan_rehearsal as rh

USER_EMAIL = "bench000@example.invalid"
LAN_HOST = "10.99.0.61"  # RFC1918 placeholder; the real LAN address never enters the repository


def recording_run(output="token-value"):
    seen = []

    def run(argv, stdin=None):
        seen.append(argv)
        return output

    return run, seen


class TokenFetchHostTests(unittest.TestCase):
    def test_user_token_script_receives_the_lan_host_as_its_last_argument(self):
        run, seen = recording_run()
        token = rh.fetch_user_token(run, users_file="/u.json", user_email=USER_EMAIL, port=18090, host=LAN_HOST)
        self.assertEqual(token, "token-value")
        self.assertEqual(seen[0][-1], LAN_HOST)

    def test_trailbase_token_script_receives_the_lan_host(self):
        run, seen = recording_run()
        rh.fetch_trailbase_env(run, users_file="/u.json", user_email=USER_EMAIL, port=4000, host=LAN_HOST)
        self.assertEqual(seen[0][-1], LAN_HOST)

    def test_supabase_token_script_receives_the_lan_host_after_the_env_file(self):
        run, seen = recording_run()
        rh.fetch_supabase_env(run, users_file="/u.json", user_email=USER_EMAIL, env_file="/e.env", port=18080,
                              host=LAN_HOST)
        self.assertEqual(seen[0][-2:], ["/e.env", LAN_HOST])

    def test_appwrite_token_script_receives_the_lan_host_after_the_project(self):
        run, seen = recording_run()
        rh.fetch_appwrite_env(run, users_file="/u.json", user_email=USER_EMAIL, port=18080,
                              project="rbbench-lan3", host=LAN_HOST)
        self.assertEqual(seen[0][-2:], ["rbbench-lan3", LAN_HOST])

    def test_platform_env_passes_the_arguments_host_for_every_platform(self):
        cases = (("ruxbase", {}), ("trailbase", {}), ("supabase", {"env_file": "/e.env"}),
                 ("appwrite", {"project": "rbbench-lan3"}))
        for platform, extra in cases:
            with self.subTest(platform=platform):
                run, seen = recording_run("value")
                args = argparse.Namespace(platform=platform, users_file="/u.json", user_email=USER_EMAIL,
                                          host=LAN_HOST, **extra)
                rh.platform_env(args, run)
                self.assertIn(LAN_HOST, seen[0])

    def test_default_host_stays_loopback_for_the_tunnel_rehearsal(self):
        run, seen = recording_run()
        rh.fetch_user_token(run, users_file="/u.json", user_email=USER_EMAIL, port=18090)
        self.assertEqual(seen[0][-1], "127.0.0.1")

    def test_host_must_be_an_ipv4_literal(self):
        for bad in ("localhost", "10.0.0.1/24", "http://10.0.0.1", "10.0.0.1;id", "::1"):
            with self.subTest(host=bad), self.assertRaises(ValueError):
                rh.fetch_user_token(recording_run()[0], users_file="/u.json", user_email=USER_EMAIL,
                                    port=18090, host=bad)

    def test_token_scripts_build_their_url_from_the_host_argument(self):
        for script in (rh.TOKEN_SCRIPT, rh.TRAILBASE_TOKEN_SCRIPT, rh.SUPABASE_TOKEN_SCRIPT,
                       rh.APPWRITE_TOKEN_SCRIPT):
            with self.subTest(script=script[:40]):
                self.assertIn("{host}", script)
                self.assertNotIn("127.0.0.1:{port}", script)


if __name__ == "__main__":
    unittest.main()
