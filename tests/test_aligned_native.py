import unittest
from unittest.mock import patch
import aligned_native as a


class AlignedNativeTests(unittest.TestCase):
    def samples(self):
        return [{"wall_ms":100000+i*1000,"monotonic_ns":i*1000000000,
                 "cpu_usage_usec":i*1500000,"memory_bytes":100+i,
                 "swap_bytes":0,"oom":0,"oom_kill":0} for i in range(13)]

    def window(self):
        return {"kind":"k6_nominal_arrival_window","start_unix_ms":101000,"end_unix_ms":111000}

    def test_aligned_parent_counters(self):
        result=a.summarize(self.samples(),self.window())
        self.assertEqual(result["intervals_in_window"],10)
        self.assertEqual(result["covered_seconds"],10)
        self.assertEqual(result["cpu_mean_cores"],1.5)
        self.assertEqual(result["memory_sample_max_bytes"],111)
        self.assertFalse(result["ranked_ready"])

    def test_invalid_counter_or_clock_or_gap_fails(self):
        for field,value in (("cpu_usage_usec",0),("monotonic_ns",1),("wall_ms",100001),
                            ("oom",1),("oom_kill",1),("swap_bytes",1),("memory_bytes",-1)):
            rows=self.samples()
            rows[5][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):
                a.summarize(rows,self.window())
        with self.assertRaises(ValueError): a.summarize(self.samples()[::4],self.window())
        with self.assertRaises(ValueError): a.summarize(self.samples()[:4],self.window())

    def test_binding_is_hosted_only_and_required(self):
        with patch.dict("os.environ",{},clear=True):
            with self.assertRaises(ValueError): a.bind({})
            self.assertIsNone(a.for_trial("ruxbase"))
        with patch.dict("os.environ",{"BENCH_SHARED_ENVELOPE":"true","GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            with patch.object(a,"BOUND",None):
                with self.assertRaises(ValueError): a.for_trial("ruxbase")

    def test_parse_counters(self):
        self.assertEqual(a.counters("usage_usec 123\nuser_usec 100\n",("usage_usec",)),{"usage_usec":123})
        for raw in ("usage_usec -1","usage_usec 1\nusage_usec 2","user_usec 2","usage_usec x"):
            with self.assertRaises(ValueError): a.counters(raw,("usage_usec",))
