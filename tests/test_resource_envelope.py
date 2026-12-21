import tempfile
import unittest
from pathlib import Path
import resource_envelope as e


class EnvelopeTests(unittest.TestCase):
    def fixture(self,root):
        group=root/e.SLICE
        group.mkdir()
        for name,value in {"cpu.max":"200000 100000","memory.max":"1073741824",
                           "memory.swap.max":"0","cpuset.cpus.effective":"0-3","cgroup.procs":""}.items():
            (group/name).write_text(value)
        for name,pid in (("a",101),("b",102)):
            child=group/name
            child.mkdir()
            for key,value in {"cpu.max":"max 100000","memory.max":"max","memory.swap.max":"max",
                              "cpuset.cpus.effective":"0-3","cgroup.procs":str(pid)}.items():
                (child/key).write_text(value)
        return group

    def test_complete_shared_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            group=self.fixture(root)
            paths={"api":(101,group/"a"),"db":(102,group/"b")}
            result=e.verify_tree(root,paths,2,1073741824)
            self.assertEqual(result["service_count"],2)
            self.assertEqual(result["cpu_quota_cores"],"2")
            self.assertFalse(result["ranked_ready"])

    def test_omitted_or_outside_member_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            group=self.fixture(root)
            for paths in ({"api":(101,group/"a")},{"api":(101,root)},{"api":(999,group/"a"),"db":(102,group/"b")},
                          {"api":(101,group/"a"),"db":(102,group/"a")}):
                with self.subTest(paths=paths),self.assertRaises(ValueError):
                    e.verify_tree(root,paths,2,1073741824)

    def test_wrong_budget_or_unassigned_process_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            group=self.fixture(root)
            paths={"api":(101,group/"a"),"db":(102,group/"b")}
            for name,value in (("cpu.max","max 100000"),("memory.max","max"),
                               ("memory.swap.max","max"),("cpuset.cpus.effective","0"),("cgroup.procs","103")):
                path=group/name
                old=path.read_text()
                path.write_text(value)
                with self.subTest(name=name),self.assertRaises(ValueError):
                    e.verify_tree(root,paths,2,1073741824)
                path.write_text(old)

    def test_stricter_child_or_ancestor_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            group=self.fixture(root)
            paths={"api":(101,group/"a"),"db":(102,group/"b")}
            for path,value in ((group/"a/cpu.max","100000 100000"),(root/"memory.max","536870912")):
                old=path.read_text() if path.exists() else None
                path.write_text(value)
                with self.assertRaises(ValueError):
                    e.verify_tree(root,paths,2,1073741824)
                if old is None:path.unlink()
                else:path.write_text(old)

    def test_profile_never_admits(self):
        value=e.load_profile()
        self.assertEqual(value["competitive_candidate"]["cpu_cores"],5)
        self.assertEqual(value["competitive_candidate"]["memory_bytes"],6442450944)
        self.assertFalse(value["ranked_ready"])
