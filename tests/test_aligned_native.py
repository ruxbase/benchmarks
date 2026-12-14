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

    def test_short_workflow_boundary_accounting(self):
        rows=self.samples()[:2]
        rows[1].update(wall_ms=100100,monotonic_ns=100000000,cpu_usage_usec=150000)
        result=a.summarize_workflow(rows,10000000,90000000)
        self.assertAlmostEqual(result["cpu_mean_cores"],1.5)
        self.assertEqual(result["cpu_total_usec"],150000)
        self.assertEqual(result["memory_sample_max_bytes"],101)
        self.assertEqual(result["workload_elapsed_seconds"],0.08)
        self.assertEqual(result["boundary_elapsed_seconds"],0.1)
        self.assertFalse(result["ranked_ready"])
        self.assertEqual(result["status"],"WORKFLOW_RESOURCES_CAPTURED_REVIEW_REQUIRED")
        for begin,end in ((-1,90000000),(10000000,110000000),(90000000,10000000)):
            with self.assertRaises(ValueError): a.summarize_workflow(rows,begin,end)

    def test_workflow_rejects_oom_reset_gap_and_swap(self):
        for field,value in (("oom",1),("oom_kill",1),("cpu_usage_usec",0),("swap_bytes",1),
                            ("wall_ms",100000),("memory_bytes",-1)):
            rows=self.samples()[1:4]
            rows[1][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):
                a.summarize_workflow(rows,1100000000,2900000000)
        with self.assertRaises(ValueError):
            a.summarize_workflow(self.samples()[::4],1000000000,11000000000)

    def test_workflow_wrapper_preserves_failure_and_refuses_bad_capture(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock
        for failure in ("workload","telemetry",None):
            with self.subTest(failure=failure),tempfile.TemporaryDirectory() as tmp:
                sampler=MagicMock()
                sampler.finish_workflow.return_value={"status":"WORKFLOW_RESOURCES_CAPTURED_REVIEW_REQUIRED","ranked_ready":False}
                if failure=="telemetry":
                    sampler.finish_workflow.side_effect=ValueError("bad counters")
                @a.workflow("B04")
                def probe(platform,evidence):
                    evidence["status"]="DIAGNOSTIC_PASS"
                    if failure=="workload": raise RuntimeError("original")
                    return evidence
                evidence={}
                with patch.object(a,"for_trial",return_value=sampler),patch.object(a,"WORKFLOW_OUT",Path(tmp)):
                    if failure:
                        with self.assertRaises(RuntimeError if failure=="workload" else ValueError):
                            probe("ruxbase",evidence)
                        self.assertEqual(evidence["status"],"INCOMPLETE")
                    else:
                        self.assertIs(probe("ruxbase",evidence),evidence)
                        self.assertIn("workflow_resources",evidence)
                    sampler.start.assert_called_once()
                    sampler.stop.assert_called_once()
                    sampler.finish_workflow.assert_called_once()

    def test_unshared_workflow_unchanged(self):
        @a.workflow("B08")
        def probe(platform,evidence):
            evidence["status"]="DIAGNOSTIC_PASS"
            return evidence
        with patch.object(a,"for_trial",return_value=None):
            self.assertEqual(probe("appwrite",{}),{"status":"DIAGNOSTIC_PASS"})

    def test_block_io_parser_and_selected_interval(self):
        parsed=a.parse_io_stat("8:0 rbytes=100 wbytes=200 rios=1 wios=2 dbytes=0 dios=0\n")
        self.assertEqual(parsed,{"8:0":{"rbytes":100,"wbytes":200,"rios":1,"wios":2}})
        self.assertIsNone(a.parse_io_stat(""))
        rows=self.samples()
        for i,row in enumerate(rows):
            row["io_devices"]={"8:0":{"rbytes":i*100,"wbytes":i*200,"rios":i,"wios":i*2}}
        result=a.summarize(rows,self.window())
        self.assertEqual(result["disk_io"]["status"],"OBSERVED_REVIEW_REQUIRED")
        self.assertEqual(result["disk_io"]["read_bytes"],1000)
        self.assertEqual(result["disk_io"]["write_bytes"],2000)
        self.assertEqual(result["disk_io"]["read_operations"],10)
        self.assertEqual(result["network_io"]["status"],"NOT_MEASURED")
        full=a.summarize_workflow(rows,1000000000,11000000000)
        self.assertEqual(full["disk_io"]["write_bytes"],2400)

    def test_block_io_missingness_and_reset_not_zero(self):
        for raw in ("8:0 rbytes=0","8:0 rbytes=-1 wbytes=0 rios=0 wios=0",
                    "8:0 rbytes=0 rbytes=1 wbytes=0 rios=0 wios=0",
                    "invalid rbytes=0 wbytes=0 rios=0 wios=0"):
            with self.assertRaises(ValueError): a.parse_io_stat(raw)
        rows=self.samples()
        self.assertEqual(a.summarize(rows,self.window())["disk_io"]["status"],"NOT_MEASURED")
        for row in rows:
            row["io_devices"]={"8:0":{"rbytes":0,"wbytes":0,"rios":0,"wios":0}}
        rows[4]["io_devices"]=None
        self.assertEqual(a.summarize(rows,self.window())["disk_io"]["status"],"NOT_MEASURED")
        rows[4]["io_devices"]={"8:1":{"rbytes":0,"wbytes":0,"rios":0,"wios":0}}
        self.assertEqual(a.summarize(rows,self.window())["disk_io"]["status"],"NOT_MEASURED")
        rows[4]["io_devices"]={"8:0":{"rbytes":1,"wbytes":0,"rios":0,"wios":0}}
        with self.assertRaises(ValueError): a.summarize(rows,self.window())
