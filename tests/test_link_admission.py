import unittest
import link_admission as l


class LinkTests(unittest.TestCase):
    def test_private_only_and_distinct(self):
        self.assertEqual(l.addresses("10.0.0.1","10.0.0.2"),("10.0.0.1","10.0.0.2"))
        for a,b in (("127.0.0.1","127.0.0.1"),("8.8.8.8","10.0.0.2"),
                    ("169.254.0.1","10.0.0.2"),("100.64.0.1","10.0.0.2"),
                    ("10.0.0.1","10.0.0.1"),("localhost","10.0.0.2")):
            with self.subTest(a=a,b=b),self.assertRaises(ValueError):
                l.addresses(a,b)

    def test_route_requires_source_and_private_gateway(self):
        l.validate_route([{"dst":"10.0.0.2","dev":"eth0","prefsrc":"10.0.0.1"}],"10.0.0.1","10.0.0.2")
        for row in ({"dst":"10.0.0.2","dev":"lo","prefsrc":"10.0.0.1"},
                    {"dst":"10.0.0.2","dev":"eth0","prefsrc":"10.0.0.3"},
                    {"dst":"10.0.0.2","dev":"eth0","prefsrc":"10.0.0.1","gateway":"8.8.8.8"}):
            with self.assertRaises(ValueError):
                l.validate_route([row],"10.0.0.1","10.0.0.2")

    def test_exact_load_counts_and_latency(self):
        row={"valid":1000,"invalid":0,"dropped":0,"iterations":1000,"requests":1000,
             "latency":{"count":1000,"p(50)":1,"p(95)":2,"p(99)":3}}
        self.assertEqual(l.validate_summary(row,100)["valid"],1000)
        for bad in (dict(row,dropped=1),dict(row,valid=999),dict(row,requests=999),
                    dict(row,invalid=1),dict(row,latency=dict(row["latency"],**{"p(95)":11,"p(99)":12})),
                    dict(row,latency=dict(row["latency"],count=999))):
            with self.assertRaises(ValueError):
                l.validate_summary(bad,100)

    def test_utilization_thresholds_and_sample_coverage(self):
        rows=[{"busy_pct":20,"steal_pct":0,"iowait_pct":0,"available_bytes":3*1024**3} for _ in range(10)]
        l.validate_headroom(rows,10)
        for key,value in (("busy_pct",76),("steal_pct",3),("iowait_pct",6),("available_bytes",1)):
            bad=[dict(x) for x in rows]
            bad[0][key]=value
            with self.assertRaises(ValueError):
                l.validate_headroom(bad,10)
        with self.assertRaises(ValueError):
            l.validate_headroom(rows[:2],10)

    def test_probe_requires_all_responses(self):
        self.assertEqual(l.probe_p95([1.0]*20),1)
        for bad in ([1.0]*19,[1.0]*18+[20.0]*2,[float("nan")]*20):
            with self.assertRaises(ValueError):
                l.probe_p95(bad)

    def test_reconcile_requires_same_session_and_exact_counters(self):
        session={"execution":"OPERATOR_PRIVATE_LINK","host_pair_verified":True,
                 "source_commit":"1"*40,"source_tree":"2"*40,"nonce":"a"*32,
                 "host_receipt_sha256":{"sut":"b"*64,"generator":"c"*64}}
        common={**session,"kind":"PRIVATE_LINK_GENERATOR_DIAGNOSTIC","ranked_ready":False,
                "status":"PRIVATE_LINK_OBSERVED_REVIEW_REQUIRED","profile_sha256":l.profile_hash(),
                "link_session_fingerprint":"d"*64}
        samples=[{"busy_pct":20,"steal_pct":0,"iowait_pct":0,"available_bytes":3*1024**3} for _ in range(10)]
        target={**common,"mode":"serve","started_unix":1000,"ended_unix":1150,
                "target":{"kind":"SYNTHETIC_LINK_TARGET","ranked_ready":False,"hosted":False,
                          "accepted":61020,"total":61020,"denied":0}}
        generator={**common,"mode":"probe","started_unix":1005,"ended_unix":1040,"probe_ms":[1.0]*20,
                   "probe_p95_ms":1.0,"stages":[]}
        for rate in (100,1000,5000):
            generator["stages"].append({"rate":rate,"status":"DIAGNOSTIC_PASS","exit_code":0,
                 "headroom_status":"OBSERVED_REVIEW_REQUIRED","samples":samples,"elapsed_seconds":10.2,
                 "summary_sha256":"e"*64,"measurement":{"valid":rate*10,"invalid":0,"dropped":0,
                 "p50_ms":1,"p95_ms":2,"p99_ms":3}})
        self.assertEqual(l.reconcile(target,generator,session,now=1151)["status"],"PRIVATE_LINK_PAIR_REVIEW_REQUIRED")
        for changed in (dict(generator,link_session_fingerprint="f"*64),dict(generator,ended_unix=1160),
                        dict(generator,stages=generator["stages"][:-1]),dict(generator,ranked_ready=True)):
            with self.assertRaises(ValueError):
                l.reconcile(target,changed,session,now=1161)
        with self.assertRaises(ValueError):
            l.reconcile(dict(target,target=dict(target["target"],accepted=61019)),generator,session,now=1151)
