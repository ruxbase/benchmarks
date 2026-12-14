"""Bounded native file lifecycle repetition; never rank unlike ACLs/encodings."""
import hashlib
import math
import os
import time

ROUNDS=3
CAP=120
DATA=hashlib.sha256(b"ruxbase-benchmark-storage-v1").digest()*2048
DIGEST=hashlib.sha256(DATA).hexdigest()
CONTRACTS={
    "ruxbase":{"created":1,"updated":1,"deleted":1,"foreign_create_read_update_delete_denied":4,
               "anonymous_and_foreign_download_denied":2,"cleanup":"PASS"},
    "supabase":{"uploaded":1,"deleted":1,"denied_uploads":3,"denied_downloads":2,
                "denied_deletes":3,"peer_download_verified":True,"cleanup":"PASS"},
    "appwrite":{"uploaded":1,"deleted":1,"denied_uploads":2,"denied_downloads":2,
                "denied_deletes":2,"restored":True},
    "trailbase":{"uploaded":1,"deleted":1,"denied_uploads":4,"denied_downloads":2,
                 "denied_deletes":3,"peer_download_verified":True,"cleanup":"PASS"},
}
SCOPES={
    "ruxbase":"tenant record ACL and protected file token; peer file read not tested",
    "supabase":"tenant read; owner insert/delete; raw binary",
    "appwrite":"owner-only ACL; not equivalent tenant-wide file policy",
    "trailbase":"tenant read; owner create/delete; JSON base64 upload",
}


import aligned_native

def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def validate(platform,receipt):
    require(receipt.get("status")=="DIAGNOSTIC_PASS","storage round failed")
    require(type(receipt.get("file_bytes")) is int and receipt["file_bytes"]==len(DATA)
            and receipt.get("file_sha256")==DIGEST and receipt.get("download_verified") is True,
            "storage payload evidence incomplete")
    for key,value in CONTRACTS[platform].items():
        require(type(receipt.get(key)) is type(value) and receipt[key]==value,"storage contract mismatch: "+key)
    timings=receipt.get("single_operation_ms")
    keys={"create_with_upload","update","download","delete"} if platform=="ruxbase" else {"upload","download","delete"}
    require(isinstance(timings,dict) and set(timings)==keys,"storage timing fields mismatch")
    require(all(type(v) in (int,float) and math.isfinite(v) and v>=0 for v in timings.values()),
            "invalid storage operation latency")


@aligned_native.workflow("B08")
def run(platform,probe,evidence):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    require(platform in CONTRACTS,"unsupported storage platform")
    start=time.monotonic()
    deadline=start+CAP
    evidence.update(kind="REPEATED_NATIVE_STORAGE_DIAGNOSTIC",platform=platform,status="INCOMPLETE",
                    ranked_ready=False,scope=SCOPES[platform],cap_seconds=CAP,round_count=ROUNDS,
                    completed_rounds=0,uploads=0,verified_downloads=0,deletes=0,
                    uploaded_bytes=0,verified_download_bytes=0,cleanup_rounds=0,
                    rounds=[{"round":i+1,"status":"NOT_RUN","receipt":{}} for i in range(ROUNDS)])
    try:
        for cycle in evidence["rounds"]:
            require(deadline-time.monotonic()>=15,"insufficient storage round budget")
            cycle["status"]="INCOMPLETE"
            began=time.monotonic()
            try:
                probe(cycle["receipt"],deadline)
                validate(platform,cycle["receipt"])
                require(time.monotonic()<=deadline,"storage accounting deadline exceeded")
                cycle["status"]="PASS"
                for key in ("completed_rounds","uploads","verified_downloads","deletes","cleanup_rounds"):
                    evidence[key]+=1
                for key in ("uploaded_bytes","verified_download_bytes"):
                    evidence[key]+=len(DATA)
            finally:
                cycle["elapsed_seconds"]=time.monotonic()-began
        require(evidence["completed_rounds"]==ROUNDS,"storage rounds incomplete")
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        evidence["elapsed_seconds"]=time.monotonic()-start
        if evidence["elapsed_seconds"]>CAP:
            evidence["status"]="INCOMPLETE"
    require(evidence["status"]=="DIAGNOSTIC_PASS","storage repetition incomplete")
    return evidence
