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
# Only fixed diagnostics; never emit event payloads, auth headers or raw exceptions.
REASONS={
    "oversized SSE frame","unexpected SSE field","SSE connection rejected",
    "missing native subscription ping","SSE reader did not stop","unexpected SSE event",
    "SSE sequence gap or duplicate","invalid SSE payload","foreign or mismatched SSE delivery",
    "duplicate SSE delivery","invalid SSE timestamp","missing SSE deliveries",
    "forbidden subscription accepted","two tenant posts required","SSE mutation readback mismatch",
    "SSE owner update failed","SSE stream failure","SSE restore failed",
}


def safe_reason(exc):
    return str(exc) if type(exc) is ValueError and str(exc) in REASONS else type(exc).__name__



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
    def __init__(self,port,name,token,events,*,host="127.0.0.1"):
        self.name=name
        self.events=events
        self.stop=threading.Event()
        self.failed=threading.Event()
        self.failure_reason=None
        self.conn=http.client.HTTPConnection(host,port,timeout=12)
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
        except Exception as exc:
            if not self.stop.is_set():
                self.failure_reason=safe_reason(exc)
                self.failed.set()

    def close(self):
        self.stop.set()
        if self.conn.sock:
            try:
                self.conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        try:
            if self.thread:
                self.thread.join(2)
                require(not self.thread.is_alive(),"SSE reader did not stop")
        finally:
            self.conn.close()


def reconcile(events,expected,starts):
    seen=Counter()
    # Pinned v0.37.5 handler allocates seq=0 to the initial : ping.
    # That comment has no JSON sequence; the first data frame MUST be 1.
    seqs=Counter({name:1 for name,_,_ in expected})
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
            "sequence_contract":"initial_ping_consumes_zero",
            "last_data_sequence":{name:next_seq-1 for name,next_seq in seqs.items()},
            "request_start_to_receive_ms":{"min":min(latencies),"mean":sum(latencies)/len(latencies),"max":max(latencies)}}


def deny_subscription(port,path,token=None,*,host="127.0.0.1"):
    conn=http.client.HTTPConnection(host,port,timeout=4)
    try:
        headers={"Accept":"text/event-stream"}
        if token:
            headers["Authorization"]="Bearer "+token
        conn.request("GET",path,headers=headers)
        response=conn.getresponse()
        require(response.status in (401,403,404),"forbidden subscription accepted")
    finally:
        conn.close()


def run(port,request,rows,owner,peer,foreign,evidence=None,*,remote_admission=None):
    options={}
    if remote_admission is not None:
        import remote_transport
        require(isinstance(remote_admission,remote_transport.Admission) and remote_admission.allow_mutations is True
                and remote_admission.args.port==port,"explicit remote mutation admission required")
        remote_admission.validate(remote_admission.origin)
        options={"host":remote_admission.peer}
    if evidence is None:
        evidence={}
    evidence.update(status="INCOMPLETE",phase="preflight",subscribers_ready=0,
                    forbidden_subscriptions_denied=0,acknowledged_mutations=0,
                    verified_mutations=0,expected_pairs=0,received_frames=0,restored_posts=0)
    require(len(rows)==2 and rows[0]["tenant_id"]!=rows[1]["tenant_id"],"two tenant posts required")
    tokens=(owner,foreign)
    events=queue.Queue(maxsize=128)
    expected,starts={},{}
    subscribers=[]
    changed=set()
    def verify(path,token,want):
        status,body=request("GET",path,token)
        require(status==200 and auth_probe.matching("trailbase",body,want),"SSE mutation readback mismatch")
    try:
        evidence["phase"]="anonymous subscription denial"
        deny_subscription(port,PATH+"*",**options)
        evidence["forbidden_subscriptions_denied"]+=1
        evidence["phase"]="foreign record subscription denial"
        deny_subscription(port,PATH+str(int(rows[0]["id"][1:],16)+1),foreign,**options)
        evidence["forbidden_subscriptions_denied"]+=1
        evidence["phase"]="subscribe"
        for name,token in (("A1",owner),("A2",peer),("B1",foreign)):
            subscribers.append(Subscriber(port,name,token,events,**options))
            evidence["subscribers_ready"]+=1
        evidence["phase"]="mutate and verify"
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
                evidence["acknowledged_mutations"]+=1
                verify(path,tokens[tenant],want)
                evidence["verified_mutations"]+=1
                for name in (("A1","A2") if tenant==0 else ("B1",)):
                    expected[(name,row["id"],title)]=want
        evidence["expected_pairs"]=len(expected)
        evidence["phase"]="observe"
        collected=[]
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            try:
                collected.append(events.get(timeout=max(0.001,deadline-time.monotonic())))
            except queue.Empty:
                break
        evidence["received_frames"]=len(collected)
        evidence["frames_by_subscriber"]={sub.name:sum(1 for name,_,_ in collected if name==sub.name) for sub in subscribers}
        evidence["reader_failures"]={sub.name:sub.failure_reason for sub in subscribers if sub.failed.is_set()}
        # Record only shape and count, never actual field values.
        evidence["frame_types"]=dict(Counter(
            "update" if isinstance(body,dict) and "Update" in body else
            "error" if isinstance(body,dict) and "Error" in body else "other"
            for _,body,_ in collected))
        evidence["observed_sequences"]={sub.name:[body.get("seq") if isinstance(body,dict) and type(body.get("seq")) is int else None
                                                       for name,body,_ in collected if name==sub.name] for sub in subscribers}
        evidence["phase"]="reconcile"
        require(not evidence["reader_failures"],"SSE stream failure")
        result=reconcile(collected,expected,starts)
        result.update(subscribers=3,acknowledged_mutations=4,forbidden_subscriptions_denied=2)
    except Exception as exc:
        evidence["failure_reason"]=safe_reason(exc)
        raise
    finally:
        failures=[]
        for sub in subscribers:
            try:
                sub.close()
            except Exception as exc:
                failures.append({"phase":"close","reason":safe_reason(exc)})
        for tenant in sorted(changed):
            try:
                row=rows[tenant]
                path=read_bench.record_path("trailbase",row)
                status,_=request("PATCH",path,tokens[tenant],{"title":row["title"]})
                require(status==200,"SSE restore failed")
                verify(path,tokens[tenant],row)
                evidence["restored_posts"]+=1
            except Exception as exc:
                failures.append({"phase":"restore","reason":safe_reason(exc)})
        evidence["cleanup_failures"]=failures
        if failures:
            raise ValueError("SSE restore failed")
    evidence.update(result,phase="complete")
    return evidence
