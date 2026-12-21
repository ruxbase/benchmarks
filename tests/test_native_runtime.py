import hashlib
import io
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

import native_runtime as n


class NativeRuntimeTests(unittest.TestCase):
    def test_archive_binary_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"archive.zip"
            with zipfile.ZipFile(path,"w") as z:
                z.writestr("release/trail",b"synthetic binary")
            sha=hashlib.sha256(path.read_bytes()).hexdigest()
            with patch.object(n,"ARCHIVE_SHA256",sha):
                self.assertEqual(n.archive_member(path,time.monotonic()+3),
                                 hashlib.sha256(b"synthetic binary").hexdigest())
            with self.assertRaises(ValueError):
                n.archive_member(path,time.monotonic()+3)

    def test_inherited_limits_and_mount_visibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()/"cg"
            child=root/"parent"/"child"
            child.mkdir(parents=True)
            proc=Path(tmp)/"123"
            proc.mkdir()
            (proc/"cgroup").write_text("0::/parent/child\n")
            (root/"parent/cpu.max").write_text("100000 100000\n")
            (root/"parent/memory.max").write_text("536870912\n")
            (child/"cpu.max").write_text("200000 100000\n")
            (child/"memory.max").write_text("max\n")
            mount=f"1 0 0:1 / {root} rw - cgroup2 cgroup rw"
            with patch.object(n.os,"sched_getaffinity",return_value={0,1,2,3},create=True):
                result=n.cgroup_limits(proc,root,mount)
                self.assertEqual(result["ancestor_cpu_quota_min"],"1")
                self.assertEqual(result["observed_cpu_upper_bound"],"1")
                self.assertEqual(result["ancestor_memory_max_min_bytes"],536870912)
                self.assertEqual(result["hierarchy_levels"],3)
                with self.assertRaises(ValueError):
                    n.cgroup_limits(proc,root,mount.replace("0:1 / ","0:1 /delegated "))

    def test_refuse_unconfirmed(self):
        with self.assertRaises(ValueError):
            n.capture(123,"unused","unused",18400,{})
