import unittest
from unittest.mock import patch
import remote_resources as rr
import aligned_native as a


class RemoteResourcesTests(unittest.TestCase):
    def samples(self):
        return [{"wall_ms":100000+i*1000,"monotonic_ns":i*1000000000,
                 "cpu_usage_usec":i*1500000,"memory_bytes":100+i,
                 "swap_bytes":0,"oom":0,"oom_kill":0} for i in range(13)]

    def window(self):
        return {"kind":"k6_nominal_arrival_window","start_unix_ms":101000,"end_unix_ms":111000}

    def test_conservative_clock_alignment(self):
        result=rr.align(self.samples(),self.window(),0,100)
        self.assertEqual(result["covered_seconds"],8)
        self.assertEqual(result["cpu_mean_cores"],1.5)
        self.assertEqual(result["generator_window"],self.window())
        self.assertEqual(result["clock_evidence"],"OPERATOR_DECLARED_NOT_ATTESTED")
        self.assertFalse(result["ranked_ready"])

    def test_clock_offset_and_bad_bounds(self):
        self.assertEqual(rr.align(self.samples(),self.window(),100,100)["covered_seconds"],9)
        for offset,bound in ((0,0),(0,101),(1001,100),(True,100),(0,True)):
            with self.assertRaises(ValueError):
                rr.align(self.samples(),self.window(),offset,bound)
        with self.assertRaises(ValueError):
            rr.align(self.samples()[:5],self.window(),0,100)

    def test_sampler_uses_verified_profile_not_hosted_profile(self):
        receipt={"profile":{"cpu_cores":5,"memory_bytes":6442450944,"memory_swap_max_bytes":0}}
        sampler=a.Sampler(receipt)
        self.assertEqual(sampler.profile,receipt["profile"])

    def test_session_join_refuses_mismatch(self):
        binding={"source_commit":"1"*40,"source_tree":"2"*40,
                 "host_receipt_sha256":{"sut":"3"*64,"generator":"4"*64},
                 "link_receipt_sha256":{"target":"5"*64,"generator":"6"*64}}
        remote=dict(binding,trial_id="a"*32)
        rr.match_binding(remote,binding,"a"*32)
        for bad in (dict(remote,source_commit="7"*40),dict(remote,trial_id="b"*32),
                    dict(remote,link_receipt_sha256={})):
            with self.assertRaises(ValueError):
                rr.match_binding(bad,binding,"a"*32)

    def test_revalidate_raw_summary_and_reject_mismatched_window(self):
        import read_bench as rb
        raw={"arrival_scheduler":rb.ARRIVAL_SCHEDULER,"scenario_start_ms":101000,
             "valid":100,"invalid":0,"dropped":0,"iterations":100,"within_slo":90,
             "latency_ms":{"count":100,"p(50)":1,"p(95)":2,"p(99)":3},
             "failure_counts":dict.fromkeys(rb.FAILURE_KEYS,0),"private_post_checks":3}
        trial=dict(rb.validate_summary(raw,10,10),measurement_window=self.window(),private_post_checks=3)
        rr.validate_raw({"mode":"read"},trial,raw)
        for bad in (dict(raw,scenario_start_ms=101001),dict(raw,private_post_checks=2),
                    dict(raw,within_slo=89),dict(raw,latency_ms={"count":100,"p(50)":1,"p(95)":2,"p(99)":4})):
            with self.assertRaises(ValueError):
                rr.validate_raw({"mode":"read"},trial,bad)

    def test_feature_window_distinct_from_k6_and_short_window_rejected(self):
        import remote_resources as rr
        rows=self.samples()
        window=dict(kind="remote_feature_workflow_window",start_unix_ms=101000,end_unix_ms=111000)
        result=rr.align(rows,window,0,100)
        self.assertEqual(result["covered_seconds"],8)
        self.assertEqual(result["generator_window"]["kind"],"remote_feature_workflow_window")
        with self.assertRaises(ValueError):
            rr.align(rows,dict(window,end_unix_ms=102000),0,100)

    def test_feature_timing_rejects_wall_clock_jump(self):
        import remote_resources as rr
        receipt={"feature_window":{"kind":"remote_feature_workflow_window","start_unix_ms":101000,"end_unix_ms":111000},
                 "feature_monotonic_elapsed_ms":10000}
        self.assertEqual(rr.feature_window(receipt,90)["end_unix_ms"],111000)
        for bad in (dict(receipt,feature_monotonic_elapsed_ms=12000),
                    dict(receipt,feature_monotonic_elapsed_ms=True),
                    dict(receipt,feature_window=dict(receipt["feature_window"],kind="k6_nominal_arrival_window"))):
            with self.assertRaises(ValueError): rr.feature_window(bad,90)

    def test_feature_capture_must_bracket_both_uncertain_boundaries(self):
        window=dict(kind="remote_feature_workflow_window",start_unix_ms=101000,end_unix_ms=111000)
        rr.feature_capture_brackets(self.samples(),window,0,100)
        for rows in (self.samples()[1:],self.samples()[:-1]):
            with self.assertRaises(ValueError):
                rr.feature_capture_brackets(rows,window,0,100)

    def test_sampled_docker_inventory_fails_on_extra_or_missing_container(self):
        snapshot={"platform":"ruxbase","services":{"app":{"container_id":"a"*64},"postgres":{"container_id":"b"*64}}}
        for ids in (["a"*64,"b"*64],["a"*64],["a"*64,"b"*64,"c"*64],["a"*64,"a"*64]):
            with patch.object(rr.docker_resources,"docker",return_value="\n".join(ids)):
                if len(ids)==2 and len(set(ids))==2:
                    self.assertEqual(rr.check_container_inventory(snapshot),2)
                else:
                    with self.assertRaises(ValueError): rr.check_container_inventory(snapshot)
        with patch.object(rr.docker_resources,"docker",return_value=""):
            self.assertEqual(rr.check_container_inventory({"platform":"trailbase","services":{}}),0)

    def test_inventory_receipt_rejects_missing_checks(self):
        samples=self.samples()
        capture={"samples":samples,"before":{"snapshot":{"platform":"ruxbase","service_count":2}},
                 "sampled_inventory":{"scope":"LOCAL_DOCKER_INVENTORY_ONLY","checks":len(samples)+1,
                                      "expected_container_count":2}}
        rr.validate_sampled_inventory(capture)
        for count in (0,len(samples),len(samples)+2):
            bad=dict(capture,sampled_inventory=dict(capture["sampled_inventory"],checks=count))
            with self.assertRaises(ValueError): rr.validate_sampled_inventory(bad)
