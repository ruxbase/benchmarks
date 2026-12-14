import unittest
from unittest.mock import patch
from pathlib import Path
import native_envelope as n


class NativeEnvelopeTests(unittest.TestCase):
    def test_launch_is_nonroot_and_fixed_slice(self):
        with patch.object(n.os,"getuid",return_value=1001),patch.object(n.os,"getgid",return_value=1001):
            args=n.launch_args(["/tmp/trail","--depot","/tmp/depot","run"])
        self.assertIn("--uid=1001",args)
        self.assertIn("--gid=1001",args)
        self.assertIn("--slice=rbbenchbudget.slice",args)
        self.assertIn("--unit=rbbenchbudget-trailbase.service",args)
        self.assertEqual(args[-4:],["/tmp/trail","--depot","/tmp/depot","run"])
        with patch.object(n.os,"getuid",return_value=0),self.assertRaises(ValueError):
            n.launch_args(["/tmp/trail","run"])

    def test_exact_unit_pid_path(self):
        self.assertEqual(n.checked_path(123,Path("/sys/fs/cgroup/rbbenchbudget.slice/rbbenchbudget-trailbase.service")),
                         Path("/sys/fs/cgroup/rbbenchbudget.slice/rbbenchbudget-trailbase.service"))
        for path in (Path("/sys/fs/cgroup/user.slice"),Path("/sys/fs/cgroup/rbbenchbudget.slice/other.service")):
            with self.assertRaises(ValueError):
                n.checked_path(123,path)
        with self.assertRaises(ValueError):
            n.checked_path(1,n.EXPECTED_PATH)

    def test_snapshot_requires_outside_harness(self):
        with patch.object(n.p,"enabled",return_value=True),patch.object(n.e,"path_for",return_value=n.EXPECTED_PATH),self.assertRaises(ValueError):
            n.capture(123,{"status":"REVIEW_REQUIRED"})

    def test_continuity_rejects_replaced_binary_and_generation(self):
        import copy
        before={"status":n.p.STATUS,"ranked_ready":False,"services":{"trailbase":{"pid":123,
                "start_ticks":1,"binary_sha256":"a"*64}},"process_count":1}
        after=copy.deepcopy(before)
        after["process_count"]=2
        n.p.check_continuity(before,after)
        for key in ("pid","start_ticks","binary_sha256"):
            changed=copy.deepcopy(after)
            changed["services"]["trailbase"][key]="changed"
            with self.assertRaises(ValueError):
                n.p.check_continuity(before,changed)
