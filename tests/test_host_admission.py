import copy
import unittest
from unittest.mock import patch
import host_admission as h


class HostAdmissionTests(unittest.TestCase):
    def test_cpu_counters_exclude_guest_double_count(self):
        a=h.cpu_ticks("cpu 100 20 30 1000 5 3 2 10 50 5\n")
        b=h.cpu_ticks("cpu 110 20 35 1070 10 3 2 20 55 5\n")
        self.assertEqual(h.interval(a,b),{"busy_pct":15.0,"steal_pct":10.0,"iowait_pct":5.0})
        with self.assertRaises(ValueError):
            h.interval(b,a)
        with self.assertRaises(ValueError):
            h.cpu_ticks("cpu 1 2 3")

    def test_memory_and_swap_strict(self):
        self.assertEqual(h.memory("MemTotal: 100 kB\nMemAvailable: 50 kB\nSwapTotal: 0 kB\n"),
                         {"memory_bytes":102400,"available_bytes":51200,"swap_bytes":0})
        for bad in ("MemTotal: 100 kB\nMemAvailable: 101 kB\nSwapTotal: 0 kB",
                    "MemTotal: 100 kB\nSwapTotal: 0 kB","MemTotal: 100 MB\nMemAvailable: 50 kB\nSwapTotal: 0 kB"):
            with self.assertRaises(ValueError):
                h.memory(bad)

    def fixture(self,role):
        return {"role":role,"machine_fingerprint":"a"*64 if role=="sut" else "b"*64,
                "boot_fingerprint":"c"*64 if role=="sut" else "d"*64,
                "schema":1,"kind":"HOST_PREFLIGHT","nonce":"e"*32,"source_commit":"1"*40,
                "source_tree":"2"*40,"profile_sha256":h.profile_hash(),"started_unix":1000,"ended_unix":1030,
                "effective_cpus":8,"memory_bytes":24*1024**3,"available_bytes_min":20*1024**3,
                "disk_free_bytes":60*1024**3,"swap_bytes":0,"docker_container_count":0,
                "full_cgroup_v2":True,"tracked_clean":True,"kernel":"6.8.0","architecture":"x86_64",
                "tools":{"python":"3.12.3","git":"2.48.0","docker":"28.1.0","k6":"2.4.0"},
                "samples":[{"busy_pct":5.0,"steal_pct":0.0,"iowait_pct":0.0} for _ in range(6)],
                "elapsed_seconds":30.1,"ranked_ready":False,"execution":"OPERATOR_LOCAL_READ_ONLY"}

    def test_admission_limits_fail_closed(self):
        row=self.fixture("sut")
        self.assertEqual(h.issues(row),[])
        for key,value in (("effective_cpus",4),("disk_free_bytes",0),("swap_bytes",1),
                          ("docker_container_count",1),("full_cgroup_v2",False),
                          ("tracked_clean",False),("samples",[])):
            changed=dict(row,**{key:value})
            self.assertTrue(h.issues(changed),key)
        row["samples"][1]["steal_pct"]=3
        self.assertIn("CPU_STEAL",h.issues(row))

    def test_pair_rejects_same_host_stale_or_tampered_status(self):
        a,b=self.fixture("sut"),self.fixture("generator")
        for row in (a,b):
            row.update(status="HOST_PREFLIGHT_REVIEW_REQUIRED",issues=[])
        self.assertEqual(h.pair(a,b,now=1040)["status"],"DISTINCT_HOST_OBSERVATIONS_REVIEW_REQUIRED")
        for bad in (dict(b,machine_fingerprint=a["machine_fingerprint"]),dict(b,boot_fingerprint=a["boot_fingerprint"]),
                    dict(b,source_commit="3"*40),dict(b,nonce="f"*32),dict(b,ended_unix=1),
                    dict(b,swap_bytes=1),dict(b,status="BLOCKED")):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                h.pair(a,bad,now=1040)
        with self.assertRaises(ValueError):
            h.pair(a,b,now=3000)

    def test_fingerprint_domain_separation(self):
        self.assertNotEqual(h.fingerprint("machine","a"*32,"b"*32),h.fingerprint("boot","a"*32,"b"*32))
        self.assertNotEqual(h.fingerprint("machine","a"*32,"b"*32),h.fingerprint("machine","c"*32,"b"*32))
