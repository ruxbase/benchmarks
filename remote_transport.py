#!/usr/bin/env python3
"""Explicit operator-only private HTTP read/query/mixed transport diagnostic (04C.2)."""
import argparse
import hashlib
import hmac
import re
import sys
import subprocess

import link_admission as link


def origin_for(peer,port):
    peer=link.private_ip(peer)
    if type(port) is not int or not 1024<=port<=65535:
        raise ValueError("invalid private API port")
    return f"http://{peer}:{port}"


def check_workload(mode,rate,seconds,repeat,*,platform=None,allow_mutations=False):
    if (rate,seconds,repeat)!=(10,10,1) or mode not in ("read","query","mixed"):
        raise ValueError("private diagnostic permits one 10 RPS / 10s trial")
    if mode=="mixed" and (allow_mutations is not True or platform not in ("ruxbase","supabase","trailbase")):
        raise ValueError("explicit disposable mutation opt-in and eligible platform required")


def link_fingerprint(key,nonce,local,peer):
    return hmac.new(bytes.fromhex(key),("rb-link-v1:"+nonce+":"+":".join(sorted((local,peer)))).encode(),
                    hashlib.sha256).hexdigest()


class Admission:
    def __init__(self,args):
        self.args=args
        self.local,self.peer=link.addresses(args.local,args.peer)
        self.origin=origin_for(self.peer,args.port)
        self.trial_id=getattr(args,"trial_id",None)
        if self.trial_id is not None and not re.fullmatch(r"[a-f0-9]{32}",self.trial_id):
            raise ValueError("invalid trial id")
        self.allow_mutations=getattr(args,"allow_mutations",False)

    def validate(self,origin):
        if origin!=self.origin:
            raise ValueError("private origin differs from explicit admitted peer")
        session=link.bind_session(self.args,"generator")
        link.route(self.local,self.peer,False)
        target,th=link.receipt(self.args.target_receipt)
        probe,ph=link.receipt(self.args.probe_receipt)
        link.reconcile(target,probe,session)
        key=link.secret(self.args.key_file)
        fp=link_fingerprint(key,session["nonce"],self.local,self.peer)
        if not all(hmac.compare_digest(row["link_session_fingerprint"],fp) for row in (target,probe)):
            raise ValueError("link evidence does not bind requested endpoints")
        return {"kind":"PRIVATE_REMOTE_TRANSPORT_DIAGNOSTIC","ranked_ready":False,
                "source_commit":session["source_commit"],"source_tree":session["source_tree"],
                "host_receipt_sha256":session["host_receipt_sha256"],
                "link_receipt_sha256":{"target":th,"generator":ph},
                "route_checked":True,"peer_port":self.args.port,
                "transport":"operator_trusted_private_http",
                "application_endpoint_identity":"NOT_ATTESTED",
                "competitive_admission":"NOT_ESTABLISHED",
                **({"trial_id":self.trial_id} if self.trial_id is not None else {})}


def main():
    import read_bench
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ("local","peer","sut","generator","target-receipt","probe-receipt","key-file","dataset","out"):
        p.add_argument("--"+arg,required=True)
    p.add_argument("--port",type=int,required=True)
    p.add_argument("--platform",choices=read_bench.RANKED,required=True)
    p.add_argument("--mode",choices=("read","query","mixed"),default="read")
    p.add_argument("--allow-mutations",action="store_true")
    p.add_argument("--trial-id")
    p.add_argument("--confirm-disposable",action="store_true")
    p.add_argument("--confirm-trusted-private-network",action="store_true")
    p.set_defaults(hosted=False)
    a=p.parse_args()
    try:
        if not (a.confirm_disposable and a.confirm_trusted_private_network):
            raise ValueError("explicit disposable and trusted private network confirmation required")
        admission=Admission(a)
        return read_bench.run(a.platform,admission.origin,a.dataset,0,10,10,1,True,mode=a.mode,
                              output=a.out,remote_admission=admission)
    except (ValueError,OSError,TypeError,KeyError,subprocess.SubprocessError):
        print("Private transport admission/input failed; no credentials printed.",file=sys.stderr)
        return 2


if __name__=="__main__":
    # Use the canonical module class also imported by read_bench.
    from remote_transport import main as canonical_main
    raise SystemExit(canonical_main())
