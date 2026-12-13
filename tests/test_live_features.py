import io
import unittest
import live_features as f
import seed_ruxbase as s


class FeatureTests(unittest.TestCase):
    def test_sse_parser(self):
        stream=io.BytesIO(b': heartbeat\r\n\r\nevent: bench_posts/*\r\ndata: {"action":\r\ndata: "update"}\r\n\r\n')
        self.assertEqual(f.read_frame(stream),("bench_posts/*",{"action":"update"}))
        with self.assertRaises(EOFError):
            f.read_frame(io.BytesIO(b""))
        with self.assertRaises(s.SeedError):
            f.read_frame(io.BytesIO(b"data: "+b"x"*65536+b"\n"))

    def test_reconciliation_fail_closed(self):
        row={"id":"p1","title":"changed"}
        expected={("A","p1","changed"):row}
        starts={("p1","changed"):1.0}
        event=("A","bench_posts/*",{"action":"update","record":row},1.01)
        self.assertEqual(f.reconcile([event],expected,starts)["received_pairs"],1)
        for events in ([],[event,event],[("B",*event[1:])],[("A","STREAM_ERROR",None,1.1)]):
            with self.subTest(events=events),self.assertRaises(s.SeedError):
                f.reconcile(events,expected,starts)

    def test_schema_and_multipart(self):
        spec=f.file_schema("tenant-collection","user-collection")
        self.assertTrue(spec["fields"][-1]["protected"])
        self.assertIn("@request.body.tenant_id = @request.auth.tenant_id",spec["createRule"])
        self.assertIn("author_id = @request.auth.id",spec["deleteRule"])
        body=f.multipart({"title":"synthetic"},b"\x00\xff", "a"*16)
        self.assertIn(b'name="payload"; filename="bench.bin"',body)
        self.assertIn(b"\x00\xff",body)
        self.assertTrue(body.endswith(b"--"+b"a"*16+b"--\r\n"))
        with self.assertRaises(s.SeedError):
            f.multipart({"title":"synthetic"},b"data","bad\r\nboundary")


if __name__=="__main__":
    unittest.main()
