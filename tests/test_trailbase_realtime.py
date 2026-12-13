import io
import unittest
from unittest.mock import patch
import dataset
import trailbase_realtime as t


class TrailbaseRealtimeTests(unittest.TestCase):
    def test_ping_frame_and_limits(self):
        stream=io.BytesIO(b': ping\n\n data-invalid\n\n')
        self.assertEqual(t.frame(stream),("comment",b"ping"))
        with self.assertRaises(ValueError):
            t.frame(stream)
        self.assertEqual(t.frame(io.BytesIO(b'data: {"seq":0}\n\n')),("data",{"seq":0}))
        with self.assertRaises(ValueError):
            t.frame(io.BytesIO(b'x'*65537+b'\n'))

    def test_exact_delivery_sequence_and_foreign_denial(self):
        row=next(dataset.rows("posts",200,42))
        body={"Update":dict(row,id=1,logical_id=row["id"],published=int(row["published"])),"seq":1}
        key=("A1",row["id"],row["title"])
        expected={key:row}
        starts={key[1:]:1.0}
        good=("A1",body,1.01)
        self.assertEqual(t.reconcile([good],expected,starts)["received_pairs"],1)
        for events in ([],[good,good],[("B1",body,1.01)],
                       [("A1",dict(body,seq=0),1.01)],
                       [("A1",dict(body,seq=2),1.01)],
                       [("A1",dict(body,Update=dict(body["Update"],id=2)),1.01)],
                       [("A1",{"Error":{"status":2},"seq":0},1.01)]):
            with self.assertRaises(ValueError):
                t.reconcile(events,expected,starts)

    def test_partial_failure_evidence_without_secret(self):
        rows=list(dataset.rows("posts",200,42))[:2]
        receipt={}
        with patch.object(t,"deny_subscription",side_effect=ValueError("private raw value")):
            with self.assertRaises(ValueError):
                t.run(18400,None,rows,"a","peer","b",receipt)
        self.assertEqual(receipt["phase"],"anonymous subscription denial")
        self.assertEqual(receipt["failure_reason"],"ValueError")
        self.assertEqual(receipt["cleanup_failures"],[])
        self.assertEqual(receipt["status"],"INCOMPLETE")
        self.assertNotIn("private raw value",str(receipt))

    def test_ping_consumes_zero_per_subscriber_and_no_gaps(self):
        row=next(dataset.rows("posts",200,42))
        second=dict(row,title="Second update")
        def body(want,seq):
            return {"Update":dict(want,id=1,logical_id=want["id"],published=int(want["published"])),"seq":seq}
        expected={(name,want["id"],want["title"]):want for name in ("A1","A2") for want in (row,second)}
        starts={(row["id"],row["title"]):1.0,(second["id"],second["title"]):2.0}
        good=[("A1",body(row,1),1.01),("A2",body(row,1),1.02),
              ("A2",body(second,2),2.01),("A1",body(second,2),2.02)]
        result=t.reconcile(good,expected,starts)
        self.assertEqual(result["last_data_sequence"],{"A1":2,"A2":2})
        self.assertEqual(result["received_pairs"],4)
        for bad in (0,1,3,True):
            mutated=good[:3]+[("A1",body(second,bad),2.02)]
            with self.subTest(seq=bad),self.assertRaisesRegex(ValueError,"SSE sequence gap or duplicate"):
                t.reconcile(mutated,expected,starts)
