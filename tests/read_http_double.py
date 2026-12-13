"""Local protocol double for k6 execution evidence, never a platform benchmark."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dataset

posts = {r["id"]:r for r in dataset.rows("posts",10000,42)}
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        path=self.path
        row=posts.get(path.rsplit("/",1)[-1])
        token=self.headers.get("Authorization")
        if token!="synthetic-ci-token" or row is None or row["tenant_id"]!="t00000000000000":
            self.send_response(404)
            self.end_headers()
            return
        content=json.dumps(row).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(content)))
        self.end_headers()
        self.wfile.write(content)

server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
Path(sys.argv[1]).write_text(str(server.server_port))
server.serve_forever()
