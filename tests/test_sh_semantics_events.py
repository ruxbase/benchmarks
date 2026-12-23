"""The realtime reader used by the real-engine equivalence test, against a local stream."""
import http.server
import json
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).parent))
import seeding_semantics  # noqa: E402


class Stream(http.server.BaseHTTPRequestHandler):
    release = threading.Event()

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.send("PB_CONNECT", {"clientId": "c1"})
        self.release.wait(30)
        self.send("late", {"n": 1})

    def send(self, name, data):
        self.wfile.write(f"event:{name}\ndata:{json.dumps(data)}\n\n".encode())
        self.wfile.flush()

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


class Events(unittest.TestCase):
    def test_a_silent_stream_can_still_deliver_later(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stream)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        events = seeding_semantics.Events(server.server_address[1], "token")
        self.addCleanup(events.close)
        original = seeding_semantics.SILENCE_SECONDS
        seeding_semantics.SILENCE_SECONDS = 0.2
        self.addCleanup(setattr, seeding_semantics, "SILENCE_SECONDS", original)
        self.assertTrue(events.silent())
        Stream.release.set()
        self.assertEqual(events.next(), ("late", {"n": 1}))


if __name__ == "__main__":
    unittest.main()
