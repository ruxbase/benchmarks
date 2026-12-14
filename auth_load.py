"""Bounded common auth concurrency diagnostic. Not a sustained rate benchmark."""
from concurrent.futures import ThreadPoolExecutor
import math
import os
import statistics
import threading
import time

import auth_probe
import dataset
import read_bench

USERS=8
WIDTH=4
CAP=90
MIN_WAVE_BUDGET=40


import aligned_native

def require(ok,message):
    if not ok:
        raise ValueError(message)


def summarize(values):
    require(bool(values) and all(type(v) in (float,int) and math.isfinite(v) and v>=0 for v in values),"invalid timing")
    ordered=sorted(values)
    return {"count":len(values),"min":ordered[0],"median":statistics.median(ordered),"max":ordered[-1]}


@aligned_native.workflow("B04")
def run(platform,origin,manifest,credentials,evidence,*,anon_key=None,appwrite_project=None,supabase_auth_origin=None,remote_admission=None):
    if remote_admission is None:
        require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
                "fresh hosted CI required")
    else:
        import remote_transport
        import vps_envelope
        vps_envelope.guard(True)
        require(isinstance(remote_admission,remote_transport.Admission) and supabase_auth_origin is None,
                "explicit private admission and official gateway required")
        remote_admission.validate(origin)
    require(platform in read_bench.RANKED,"unsupported platform")
    if remote_admission is None:
        read_bench.target_origin(origin)
    if supabase_auth_origin:
        require(platform=="supabase","invalid direct auth origin")
        read_bench.target_origin(supabase_auth_origin)
    # Fixed disjoint tenants; each synthetic account is used only once.
    jobs=[]
    for tenant in range(USERS):
        uid=dataset.record_id("u",tenant*2)
        entry=credentials[uid]
        require(entry["email"]==f"bench{tenant*2:03d}@example.invalid" and
                isinstance(entry["password"],str) and bool(entry["password"]),"invalid fixture credentials")
        jobs.append((tenant,entry))
    evidence.update(kind="AUTH_CONCURRENCY_DIAGNOSTIC",platform=platform,status="INCOMPLETE",
                    ranked_ready=False,mode="two_fixed_waves",planned=USERS,workers=WIDTH,
                    cap_seconds=CAP,topology="direct_auth_rest" if supabase_auth_origin else "native_api",
                    fixture_post_count=manifest["post_count"],attempts=[{"slot":i,"status":"NOT_RUN"} for i in range(USERS)])
    started=time.monotonic()
    deadline=started+CAP

    def attempt(job,barrier):
        slot,entry=job
        item={"slot":slot,"status":"FAIL"}
        try:
            barrier.wait(timeout=3)
            start=time.monotonic()
            require(start<deadline,"deadline expired")
            item["start_offset_ms"]=(start-started)*1000
            receipt=auth_probe.probe(platform,origin,manifest,slot,0,entry["email"],entry["password"],
                                     anon_key,appwrite_project,supabase_auth_origin,
                                     **({"remote_admission":remote_admission} if remote_admission is not None else {}))
            require(receipt.get("platform")==platform and receipt.get("status")=="DIAGNOSTIC_PASS" and
                    receipt.get("ranked_ready") is False and receipt.get("cross_tenant_denied") is True and
                    receipt.get("anonymous_denied") is True and bool(receipt.get("session_cleanup")),"incomplete auth evidence")
            for field in ("login_ms","token_ready_ms","authorized_read_ms"):
                value=receipt[field]
                require(type(value) in (float,int) and math.isfinite(value) and value>=0,"invalid auth timing")
                item[field]=value
            require(item["token_ready_ms"]+0.001>=item["login_ms"],"invalid token readiness")
            item.update(status="DIAGNOSTIC_PASS",cross_tenant_denied=True,anonymous_denied=True,
                        session_cleanup=receipt["session_cleanup"])
        except Exception as exc:
            # Never emit raw exceptions or secrets.
            item["failure_class"]=type(exc).__name__
        finally:
            item["end_offset_ms"]=(time.monotonic()-started)*1000
            if "start_offset_ms" in item:
                item["workflow_ms"]=item["end_offset_ms"]-item["start_offset_ms"]
        return item

    for offset in range(0,USERS,WIDTH):
        if deadline-time.monotonic()<MIN_WAVE_BUDGET:
            break
        barrier=threading.Barrier(WIDTH)
        with ThreadPoolExecutor(max_workers=WIDTH) as pool:
            futures=[pool.submit(attempt,job,barrier) for job in jobs[offset:offset+WIDTH]]
            for future in futures:
                item=future.result()
                evidence["attempts"][item["slot"]]=item
        if any(x["status"]!="DIAGNOSTIC_PASS" for x in evidence["attempts"][offset:offset+WIDTH]):
            break
    elapsed=time.monotonic()-started
    items=evidence["attempts"]
    successful=[x for x in items if x["status"]=="DIAGNOSTIC_PASS"]
    evidence.update(elapsed_seconds=elapsed,passed=len(successful),
                    failed=sum(x["status"]=="FAIL" for x in items),
                    not_run=sum(x["status"]=="NOT_RUN" for x in items),
                    within_cap=elapsed<=CAP)
    require(len(successful)==USERS and elapsed<=CAP,"auth concurrency diagnostic incomplete")
    evidence["latency_ms"]={field:summarize([x[field] for x in successful])
                            for field in ("login_ms","token_ready_ms","authorized_read_ms","workflow_ms")}
    evidence["status"]="DIAGNOSTIC_PASS"
    return evidence
