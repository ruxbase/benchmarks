"""Loopback HTTP protocol double; no actual BaaS performance evidence."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import sys
from threading import Lock
from urllib.parse import urlsplit,parse_qs

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dataset

posts={r["id"]:r for r in dataset.rows("posts",10000,42)}
lock=Lock()
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,status,body=None):
        self.send_response(status)
        if body is not None:
            data=json.dumps(body).encode()
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        if body is not None: self.wfile.write(data)
    def allowed(self):
        return self.headers.get("Authorization")=="synthetic-ci-token"
    def do_GET(self):
        u=urlsplit(self.path)
        if not self.allowed():
            return self.reply(404)
        with lock:
            if u.path=="/api/collections/bench_posts/records":
                q=parse_qs(u.query)
                threshold=int(re.fullmatch(r"n >= (\d+)",q["filter"][0])[1])
                rows=sorted((r for r in posts.values() if r["tenant_id"]=="t00000000000000" and r["n"]>=threshold),key=lambda r:(r["n"],r["id"]))[:int(q["perPage"][0])]
                return self.reply(200,{"items":rows})
            row=posts.get(u.path.rsplit("/",1)[-1])
            if row is None or row["tenant_id"]!="t00000000000000":
                return self.reply(404)
            return self.reply(200,row)
    def do_POST(self):
        if self.path!="/api/collections/bench_users/auth-with-password":
            return self.reply(404)
        body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body!={"identity":"bench000@example.invalid","password":"synthetic-ci-password"}:
            return self.reply(400)
        return self.reply(200,{"token":"synthetic-ci-token","record":{"id":"u00000000000000","email":"bench000@example.invalid","collectionName":"bench_users"}})
    def do_PATCH(self):
        if not self.allowed(): return self.reply(404)
        data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with lock:
            row=posts.get(self.path.rsplit("/",1)[-1])
            if row is None or row["author_id"]!="u00000000000000" or set(data)!={"title"}:
                return self.reply(404)
            row.update(data)
            return self.reply(200,row)

server=ThreadingHTTPServer(("0.0.0.0",8080) if sys.argv[1]=="--container-ci" else ("127.0.0.1",0),Handler)
if sys.argv[1]!="--container-ci":
    Path(sys.argv[1]).write_text(str(server.server_port))
server.serve_forever()
