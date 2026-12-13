"""Bounded actual TrailBase SSE diagnostics; no recovery or load qualification."""
import http.client
import json
import queue
import socket
import threading
import time
import secrets
from collections import Counter

import auth_probe
import read_bench

PATH="/api/records/v1/bench_posts/subscribe/"


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def frame(stream):
    data=[]
    comment=None
    total=0
    while True:
        line=stream.readline(65537)
        if not line:
            raise EOFError("SSE ended")
        total+=len(line)
        require(len(line)<=65536 and total<=131072,"oversized SSE frame")
        line=line.rstrip(b"\r\n")
        if not line:
            if data:
                return "data",json.loads(b"\n".join(data))
            if comment is not None:
                return "comment",comment
            total=0
        elif line.startswith(b":"):
            comment=line[1:].strip()
        elif line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))
        else:
            require(False,"unexpected SSE field")


class Subscriber:
    def __init__(self,port,name,token,events):
        self.name=name
        self.events=events
        self.stop=threading.Event()
        self.failed=threading.Event()
        self.conn=http.client.HTTPConnection("127.0.0.1",port,timeout=12)
        self.thread=None
        try:
            self.conn.request("GET",PATH+"*",headers={"Authorization":"Bearer "+token,"Accept":"text/event-stream"})
            self.response=self.conn.getresponse()
            require(self.response.status==200 and self.response.getheader("Content-Type","").startswith("text/event-stream"),
                    "SSE connection rejected")
            require(frame(self.response)==("comment",b"ping"),"missing native subscription ping")
            self.thread=threading.Thread(target=self.read,daemon=True)
            self.thread.start()
        except BaseException:
            self.conn.close()
            raise

    def read(self):
        try:
            while not self.stop.is_set():
                kind,body=frame(self.response)
                if kind=="comment":
                    continue
                self.events.put_nowait((self.name,body,time.monotonic()))
        except Exception:
            if not self.stop.is_set():
                self.failed.set()

    def close(self):
        self.stop.set()
        if self.conn.sock:
            try:
                self.conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self.thread:
            self.thread.join(2)
            require(not self.thread.is_alive(),"SSE reader did not stop")
        self.conn.close()


def reconcile(events,expected,starts):
    seen=Counter()
    seqs=Counter()
    latencies=[]
    for subscriber,event,received in events:
        require(isinstance(event,dict) and set(event)=={"Update","seq"},"unexpected SSE event")
        require(type(event["seq"]) is int and event["seq"]==seqs[subscriber],"SSE sequence gap or duplicate")
        seqs[subscriber]+=1
        row=event["Update"]
        require(isinstance(row,dict),"invalid SSE payload")
        key=(subscriber,row.get("logical_id"),row.get("title"))
        require(key in expected and auth_probe.matching("trailbase",row,expected[key]),
                "foreign or mismatched SSE delivery")
        seen[key]+=1
        require(seen[key]==1,"duplicate SSE delivery")
        delay=(received-starts[key[1:]])*1000
        require(delay>=0,"invalid SSE timestamp")
        latencies.append(delay)
    require(set(seen)==set(expected),"missing SSE deliveries")
    return {"status":"DIAGNOSTIC_PASS","expected_pairs":len(expected),"received_pairs":len(seen),
            "duplicates":0,"missing":0,"unexpected":0,"sequence_gaps":0,
            "request_start_to_receive_ms":{"min":min(latencies),"mean":sum(latencies)/len(latencies),"max":max(latencies)}}


def deny_subscription(port,path,token=None):
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=4)
    try:
        headers={"Accept":"text/event-stream"}
        if token:
            headers["Authorization"]="Bearer "+token
        conn.request("GET",path,headers=headers)
        response=conn.getresponse()
        require(response.status in (401,403,404),"forbidden subscription accepted")
    finally:
        conn.close()


def run(port,request,rows,owner,peer,foreign):
    require(len(rows)==2 and rows[0]["tenant_id"]!=rows[1]["tenant_id"],"two tenant posts required")
    tokens=(owner,foreign)
    events=queue.Queue(maxsize=128)
    expected,starts={},{}
    subscribers=[]
    changed=set()
    def verify(path,token,want):
        status,body=request("GET",path,token)
        require(status==200 and auth_probe.matching("trailbase",body,want),"SSE mutation readback mismatch")
    deny_subscription(port,PATH+"*")
    deny_subscription(port,PATH+str(int(rows[0]["id"][1:],16)+1),foreign)
    try:
        for name,token in (("A1",owner),("A2",peer),("B1",foreign)):
            subscribers.append(Subscriber(port,name,token,events))
        nonce=secrets.token_hex(6)
        for step in range(2):
            for tenant,row in enumerate(rows):
                path=read_bench.record_path("trailbase",row)
                title=f"Bench SSE {nonce} {step} {tenant}"
                want=dict(row,title=title)
                changed.add(tenant)
                starts[(row["id"],title)]=time.monotonic()
                status,_=request("PATCH",path,tokens[tenant],{"title":title})
                require(status==200,"SSE owner update failed")
                verify(path,tokens[tenant],want)
                for name in (("A1","A2") if tenant==0 else ("B1",)):
                    expected[(name,row["id"],title)]=want
        collected=[]
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            try:
                collected.append(events.get(timeout=max(0.001,deadline-time.monotonic())))
            except queue.Empty:
                break
        require(not any(sub.failed.is_set() for sub in subscribers),"SSE stream failure")
        result=reconcile(collected,expected,starts)
        result.update(subscribers=3,acknowledged_mutations=4,forbidden_subscriptions_denied=2)
    finally:
        for sub in subscribers:
            sub.close()
        for tenant in sorted(changed):
            row=rows[tenant]
            path=read_bench.record_path("trailbase",row)
            status,_=request("PATCH",path,tokens[tenant],{"title":row["title"]})
            require(status==200,"SSE restore failed")
            verify(path,tokens[tenant],row)
    result["restored_posts"]=len(changed)
    return result
