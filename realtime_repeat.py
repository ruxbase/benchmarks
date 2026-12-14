"""Repeat bounded native Realtime fanout contracts; never rank unlike producers."""
import json
import os
import subprocess
import time

ROUNDS=3
CAP=180
PLATFORMS=("ruxbase","supabase","appwrite","trailbase")


import aligned_native

def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def node_round(script,payload,receipt,deadline,timeout):
    remaining=min(timeout,deadline-time.monotonic())
    require(remaining>=15,"insufficient Realtime process budget")
    process=subprocess.run(["node",str(script)],input=json.dumps(payload),text=True,
                           capture_output=True,timeout=remaining,check=False)
    require(len(process.stdout)<65536,"oversized Realtime receipt")
    receipt.update(json.loads(process.stdout))
    require(process.returncode==0,"native Realtime process failed")


@aligned_native.workflow("B05")
def run(platform,probe,evidence):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    require(platform in PLATFORMS,"unsupported Realtime platform")
    start=time.monotonic()
    deadline=start+CAP
    evidence.update(kind="REPEATED_REALTIME_FANOUT_DIAGNOSTIC",platform=platform,status="INCOMPLETE",
                    ranked_ready=False,cap_seconds=CAP,round_count=ROUNDS,
                    producer="scoped_setup_key_diagnostic_only" if platform=="appwrite" else "ordinary_owner",
                    subscriber_identity="two connections of same tenant A user, one tenant B user" if platform=="ruxbase" else "three distinct ordinary users",
                    anonymous_contract={"ruxbase":"NOT_TESTED","trailbase":"subscription_denied",
                                        "supabase":"subscribed_observer","appwrite":"subscribed_observer"}[platform],
                    reconnect_replay_contract="NOT_TESTED",completed_rounds=0,
                    acknowledged_mutations=0,expected_pairs=0,received_pairs=0,restored_posts=0,
                    rounds=[{"round":i+1,"status":"NOT_RUN","receipt":{}} for i in range(ROUNDS)])
    try:
        for cycle in evidence["rounds"]:
            require(deadline-time.monotonic()>=30,"insufficient Realtime round budget")
            cycle["status"]="INCOMPLETE"
            receipt=cycle["receipt"]
            started=time.monotonic()
            try:
                probe(receipt,deadline)
                require(receipt.get("status")=="DIAGNOSTIC_PASS","Realtime round not successful")
                for key,value in (("acknowledged_mutations",4),("expected_pairs",6),("received_pairs",6),
                                  ("missing",0),("duplicates",0),("unexpected",0),("restored_posts",2)):
                    require(type(receipt.get(key)) is int and receipt[key]==value,"Realtime round counter mismatch")
                require(receipt.get("frames_by_subscriber")==({"A1":2,"A2":2,"B1":2,"anon":0}
                        if platform in ("supabase","appwrite") else {"A1":2,"A2":2,"B1":2}),
                        "Realtime subscriber accounting mismatch")
                if platform=="trailbase":
                    require(receipt.get("forbidden_subscriptions_denied")==2 and receipt.get("sequence_gaps")==0
                            and receipt.get("cleanup_failures")==[],"TrailBase subscription evidence incomplete")
                if platform in ("supabase","appwrite"):
                    require(receipt.get("ready_subscribers")==3 and receipt.get("ready_anonymous_observer")==1,
                            "Realtime subscription readiness incomplete")
                if platform=="supabase":
                    for key,value in (("restore_expected_pairs",3),("restore_received_frames",3),
                                      ("restore_received_pairs",3),("closed_subscribers",4)):
                        require(type(receipt.get(key)) is int and receipt[key]==value,
                                "Supabase restore drain or close evidence incomplete")
                    require(receipt.get("stream_failures")==[],"Supabase stream failure")
                if platform=="appwrite":
                    require(receipt.get("producer")=="scoped_setup_key_diagnostic_only" and
                            receipt.get("native_mixed_enabled") is False,"Appwrite producer contract changed")
                require(time.monotonic()<=deadline,"Realtime accounting deadline exceeded")
                cycle["status"]="PASS"
                evidence["completed_rounds"]+=1
                for key in ("acknowledged_mutations","expected_pairs","received_pairs","restored_posts"):
                    evidence[key]+=receipt[key]
            finally:
                cycle["elapsed_seconds"]=time.monotonic()-started
        require((evidence["completed_rounds"],evidence["acknowledged_mutations"],evidence["expected_pairs"],
                 evidence["received_pairs"],evidence["restored_posts"])==(3,12,18,18,6),
                "Realtime aggregate mismatch")
        evidence["status"]="DIAGNOSTIC_PASS"
    finally:
        evidence["elapsed_seconds"]=time.monotonic()-start
        if evidence["elapsed_seconds"]>CAP:
            evidence["status"]="INCOMPLETE"
    require(evidence["status"]=="DIAGNOSTIC_PASS","repeated Realtime incomplete")
    return evidence
