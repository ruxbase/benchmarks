"""TDD for the TUNNEL_REHEARSAL path: an SSH forward to SUT loopback, never LAN evidence.

The rehearsal exercises the real runner, k6 and samplers. Its receipts are labelled
origin_kind=TUNNEL_REHEARSAL and are not LAN measurements.
"""

import unittest

import local_lan_rehearsal as rh

TUNNEL = 28090
ORIGIN = f"http://127.0.0.1:{TUNNEL}"
USER_ID = "u0000000000000001"
USER_EMAIL = "bench000@example.invalid"


class RehearsalOriginTests(unittest.TestCase):
    def test_admits_only_the_canonical_loopback_tunnel_origin(self):
        self.assertEqual(rh.admit_rehearsal_origin(ORIGIN, TUNNEL)["origin"], ORIGIN)

    def test_refuses_every_non_canonical_form(self):
        bad_origins = (
            "http://10.99.0.61:28090",
            "http://localhost:28090",
            "https://127.0.0.1:28090",
            "http://127.0.0.1:18090",
            "http://user:secret@127.0.0.1:28090",
            "http://127.0.0.1:28090/",
            "http://127.0.0.1:28090?x=1",
        )
        for origin in bad_origins:
            with self.subTest(origin=origin):
                with self.assertRaises(ValueError):
                    rh.admit_rehearsal_origin(origin, TUNNEL)

    def test_refuses_privileged_or_out_of_range_tunnel_ports(self):
        for port in (0, 80, 70000):
            with self.subTest(port=port):
                with self.assertRaises(ValueError):
                    rh.admit_rehearsal_origin(f"http://127.0.0.1:{port}", port)


class RehearsalWorkloadTests(unittest.TestCase):
    def test_workload_is_labelled_as_tunnel_rehearsal_not_lan(self):
        workload = rh.build_rehearsal_workload("ruxbase", ORIGIN, MANIFEST, "read", 100, 10, tunnel_port=TUNNEL)
        self.assertEqual(workload["origin"], ORIGIN)
        self.assertEqual(workload["origin_kind"], rh.REHEARSAL_KIND)
        self.assertEqual(workload["mode"], "read")

    def test_lan_origin_is_not_accepted_by_the_rehearsal_builder(self):
        with self.assertRaises(ValueError):
            rh.build_rehearsal_workload("ruxbase", "http://10.99.0.61:18090", MANIFEST, "read", 100, 10,
                                        tunnel_port=TUNNEL)


class UserTokenTests(unittest.TestCase):
    def test_token_is_returned_from_stdout_and_never_placed_in_arguments(self):
        seen = {}

        def run(argv, stdin):
            seen["argv"], seen["stdin"] = argv, stdin
            return "tok.value.123\n"

        token = rh.fetch_user_token(run, users_file="/path/users.local.json", user_email=USER_EMAIL, port=18090)
        self.assertEqual(token, "tok.value.123")
        self.assertNotIn("tok.value.123", " ".join(seen["argv"]))
        self.assertIn("auth-with-password", seen["stdin"])

    def test_empty_or_multiline_output_is_refused(self):
        for output in ("", "a\nb\n"):
            with self.subTest(output=output):
                with self.assertRaises(ValueError):
                    rh.fetch_user_token(lambda argv, stdin: output, users_file="/p", user_email=USER_EMAIL, port=18090)


MANIFEST = {"profile": "small", "post_count": 200, "seed": 42}


class CommandTests(unittest.TestCase):
    def test_ssh_command_reuses_the_existing_master_without_a_new_login(self):
        argv = rh.ssh_command("/tmp/cm-x", "lab-sut", "echo ok")
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("ControlPath=/tmp/cm-x", argv)
        self.assertEqual(argv[-2:], ["lab-sut", "echo ok"])

    def test_remote_argv_runner_quotes_each_argument_and_passes_stdin(self):
        from unittest import mock

        seen = {}

        def fake_checked(argv, stdin=None):
            seen["argv"], seen["stdin"] = argv, stdin
            return ""

        with mock.patch("local_lan_rehearsal._checked", side_effect=fake_checked):
            rh.remote_argv_runner("/tmp/cm-x", "lab-sut")(["python3", "-", "/p with space/users.json"], "SCRIPT")
        self.assertEqual(seen["argv"][-1], "python3 - '/p with space/users.json'")
        self.assertEqual(seen["stdin"], "SCRIPT")

    def test_forward_spec_binds_loopback_on_both_ends(self):
        self.assertEqual(rh.forward_spec(TUNNEL), "127.0.0.1:28090:127.0.0.1:18090")

    def test_subprocess_failures_become_os_errors_for_the_sampler(self):
        import subprocess
        from unittest import mock

        failure = subprocess.CalledProcessError(255, ["ssh"])
        with mock.patch("local_lan_rehearsal.subprocess.run", side_effect=failure):
            with self.assertRaises(OSError):
                rh.run_local(["top"])

    def test_cli_bounds_refuse_unsupported_modes_and_rates(self):
        base = ["--dataset", "/d", "--out-root", "/o", "--users-file", "/u", "--project", "rbbench-375d5470ea20",
                "--ssh-target", "lab-sut", "--control-path", "/tmp/cm"]
        with self.assertRaises(SystemExit):
            rh.parse_args(["--mode", "timed_crud", "--rate", "100", *base])
        with self.assertRaises(SystemExit):
            rh.parse_args(["--mode", "read", "--rate", "0", *base])
        self.assertEqual(rh.parse_args(["--mode", "read", "--rate", "100", *base]).seconds, 10)


if __name__ == "__main__":
    unittest.main()
