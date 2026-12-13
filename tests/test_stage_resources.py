import unittest
from unittest.mock import patch
import stage_resources as s


class AlignedTests(unittest.TestCase):
    def window(self):
        return {"kind":"k6_nominal_arrival_window","start_unix_ms":10000,"end_unix_ms":20000}

    def sample(self,a,b,cpu=100,mem=1000):
        return {"start_unix_ms":a,"end_unix_ms":b,"elapsed_ms":b-a,
                "stack_cpu_percent":cpu,"stack_memory_bytes":mem}

    def test_exclude_setup_teardown_and_partial_samples(self):
        rows=[self.sample(8000,9000),self.sample(9500,10500),self.sample(11000,12000,50,100),
              self.sample(14000,15000,150,300),self.sample(19500,20500),self.sample(21000,22000)]
        r=s.summarize_samples(rows,self.window())
        self.assertEqual(r["samples_in_window"],2)
        self.assertEqual(r["samples_excluded"],4)
        self.assertEqual(r["cpu_percent"]["sample_mean"],100)
        self.assertEqual(r["memory_bytes"]["sample_max"],300)

    def test_fail_closed_insufficient_and_clock_jump(self):
        with self.assertRaises(ValueError):
            s.summarize_samples([self.sample(10000,11000)],self.window())
        rows=[self.sample(10000,11000),dict(self.sample(12000,13000),elapsed_ms=100)]
        with self.assertRaises(ValueError):
            s.summarize_samples(rows,self.window())

    def test_guard(self):
        s.validate_config("rbbench-local",["app","db"],"http://127.0.0.1:8090")
        for project,services,origin in (("production",["app"],"http://127.0.0.1:8090"),
                ("rbbench-local",["app","app"],"http://127.0.0.1:8090"),
                ("rbbench-local",["app"],"http://example.com:8090")):
            with self.assertRaises(ValueError):
                s.validate_config(project,services,origin)

    def test_origin_bound_to_inventory(self):
        with patch.object(s.resources,"docker",return_value='{"8080/tcp":[{"HostIp":"127.0.0.1","HostPort":"18080"}]}'):
            s.port_binding(["a"],"http://127.0.0.1:18080",1)
            with self.assertRaises(ValueError):
                s.port_binding(["a"],"http://127.0.0.1:18081",1)
        with patch.object(s.resources,"docker",return_value='{"8080/tcp":[{"HostIp":"0.0.0.0","HostPort":"18080"}]}'):
            with self.assertRaises(ValueError):
                s.port_binding(["a"],"http://127.0.0.1:18080",1)

if __name__=="__main__":
    unittest.main()
