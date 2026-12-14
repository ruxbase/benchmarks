#!/usr/bin/env python3
"""Reconcile explicit SUT-local storage exports; never authenticate their origin."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import dataset
import remote_storage
import remote_resources
import storage_repeat
import vps_envelope as v

SLOTS={"ruxbase":("wrong_tenant",),"supabase":("wrong_tenant","foreign","anonymous"),
       "appwrite":("foreign","anonymous"),"trailbase":("wrong_tenant","wrong_owner","foreign","anonymous")}
DELETE_COUNTS={"ruxbase":2,"supabase":3,"appwrite":2,"trailbase":3}


def need(ok,msg):
    if not ok: raise ValueError(msg)


def reconcile(receipt,witness,offset_ms,uncertainty_ms):
    need(type(offset_ms) is int and abs(offset_ms)<=1000 and type(uncertainty_ms) is int
         and 1<=uncertainty_ms<=100,"invalid independently declared clock bound")
    platform=receipt["platform"]
    need(platform in SLOTS and receipt["kind"]=="PRIVATE_REMOTE_FEATURE_DIAGNOSTIC"
         and receipt["mode"]=="storage-lifecycle" and receipt["status"]=="API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED"
         and receipt["ranked_ready"] is False and receipt["private_route_rechecked"] is True,"incomplete API evidence")
    binding=receipt["remote_transport"]
    trial=binding["trial_id"]
    remote_resources.match_binding(binding,witness["binding"],trial)
    need(witness["binding"]["trial_id"]==trial,"witness trial differs")
    need(witness["kind"]=="SUT_STORAGE_OPERATOR_EXPORT" and witness["platform"]==platform
         and witness["ranked_ready"] is False and witness["provenance"]=="OPERATOR_EXPORT_NOT_AUTHENTICATED",
         "invalid witness scope")
    def ident(slot):
        raw=remote_storage.identifier(trial,slot)
        return "x"+raw[1:] if platform=="ruxbase" else raw
    owner=ident("owner")
    row=receipt["storage"]
    need(row["status"]=="API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED" and row["trial_object_id"]==owner
         and row["negative_object_ids"]==[ident(slot) for slot in SLOTS[platform]]
         and row["denied_uploads"]==len(SLOTS[platform]) and row["denied_deletes"]==DELETE_COUNTS[platform]
         and row["denied_downloads"]==2 and row["uploaded"]==row["deleted"]==1
         and row["download_verified"] is True and row["file_bytes"]==len(storage_repeat.DATA)
         and row["file_sha256"]==storage_repeat.DIGEST and row["independent_sut_verification"]=="REQUIRED",
         "invalid ordinary storage accounting")
    if platform=="ruxbase":
        need(row["denied_updates"]==1 and row["updated"]==1 and row["foreign_record_read_denied"] is True,
             "Ruxbase record ACL evidence missing")
    if platform in ("supabase","trailbase"):
        need(row["peer_download_verified"] is True,"peer download not established")
    window=receipt["feature_window"]
    start,end=window["start_unix_ms"],window["end_unix_ms"]
    need(window["kind"]=="remote_feature_workflow_window" and type(start) is int and type(end) is int
         and 0<end-start<=90000,"invalid feature window")
    live_start,live_end=row["live_checkpoint_start_unix_ms"],row["live_checkpoint_end_unix_ms"]
    need(type(live_start) is int and type(live_end) is int and start<=live_start<live_end<=end,
         "invalid confirmed live interval")
    snapshots=witness["snapshots"]
    need(isinstance(snapshots,list) and len(snapshots)==3,"exact three checkpoints required")
    for snap,phase in zip(snapshots,("before","live","after")):
        need(set(snap)=={"phase","observed_unix_ms","objects","physical_objects","native_export_sha256"}
             and snap["phase"]==phase and type(snap["observed_unix_ms"]) is int
             and re.fullmatch(r"[a-f0-9]{64}",snap["native_export_sha256"]),"invalid storage checkpoint")
    before,live,after=snapshots
    need(before["observed_unix_ms"]<=start+offset_ms-uncertainty_ms
         and live_start+offset_ms+uncertainty_ms<=live["observed_unix_ms"]<=live_end+offset_ms-uncertainty_ms
         and after["observed_unix_ms"]>=end+offset_ms+uncertainty_ms
         and after["observed_unix_ms"]-before["observed_unix_ms"]<=180000,"unbracketed checkpoints")
    for snap in (before,after):
        need(snap["objects"]==[] and type(snap["physical_objects"]) is int and snap["physical_objects"]==0,
             "nonempty storage baseline or cleanup")
    objects=live["objects"]
    need(isinstance(objects,list) and len(objects)==1 and type(live["physical_objects"]) is int
         and live["physical_objects"]==1,"unexpected live object or denied create persisted")
    acl=(['read("user:u00000000000000")','delete("user:u00000000000000")'] if platform=="appwrite"
         else "TENANT_READ_OWNER_MUTATION")
    want={"id":owner,"bytes":len(storage_repeat.DATA),"sha256":storage_repeat.DIGEST,
          "owner":dataset.record_id("u",0),"tenant":dataset.record_id("t",0),"acl":acl}
    need(objects[0]==want,"native object content/ACL mismatch")
    return {"kind":"STORAGE_WITNESS_RECONCILIATION","status":"CONTENT_MATCH_REVIEW_REQUIRED",
            "ranked_ready":False,"platform":platform,"trial_id":trial,"competitive_admission":"HOLD",
            "independent_review":"REQUIRED","provenance":"OPERATOR_EXPORT_NOT_AUTHENTICATED",
            "clock_evidence":"OPERATOR_DECLARED_NOT_ATTESTED","physical_cleanup":"REPORTED_NOT_ATTESTED",
            "limitations":["no live adapter or authenticated export origin","single live snapshot cannot prove transient absence",
                           "native policy and raw export inspection required"]}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("workload","witness","out"): p.add_argument("--"+name,required=True)
    p.add_argument("--clock-offset-ms",type=int,required=True)
    p.add_argument("--clock-uncertainty-ms",type=int,required=True)
    p.add_argument("--confirm-clock-bound",action="store_true")
    args=p.parse_args()
    try:
        need(args.confirm_clock_bound and not Path(args.out).resolve().is_relative_to(v.ROOT),"explicit clock bound and private output required")
        need(not Path(args.out).exists(),"new output required")
        r,rh=remote_resources.read(args.workload)
        w,wh=remote_resources.read(args.witness)
        result=reconcile(r,w,args.clock_offset_ms,args.clock_uncertainty_ms)
        result.update(workload_sha256=rh,witness_sha256=wh)
        v.private_write(args.out,json.dumps(result,indent=2,allow_nan=False)+"\n")
        return 0
    except (ValueError,OSError,KeyError,TypeError,AttributeError):
        print("Storage witness refused; independent acceptance remains HOLD.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
