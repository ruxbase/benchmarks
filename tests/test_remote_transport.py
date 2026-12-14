import hashlib
import hmac
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import remote_transport as t
import read_bench as r


class RemoteTransportTests(unittest.TestCase):
    def test_only_exact_private_literal_and_port(self):
        self.assertEqual(t.origin_for("10.1.2.3",18090),"http://10.1.2.3:18090")
        for ip in ("127.0.0.1","8.8.8.8","100.64.0.1","localhost","10.1.2.3/path","::1"):
            with self.assertRaises(ValueError):
                t.origin_for(ip,18090)
        for port in (80,65536,True,"18090"):
            with self.assertRaises(ValueError):
                t.origin_for("10.1.2.3",port)
        with self.assertRaises(ValueError):
            r.target_origin("http://10.1.2.3:18090")

    def test_read_only_bounded_and_no_implicit_enablement(self):
        for mode,rate,seconds,repeat in (("mixed",10,10,1),("read",100,10,1),("query",10,20,1),("read",10,10,2)):
            with self.assertRaises(ValueError):
                t.check_workload(mode,rate,seconds,repeat)
        t.check_workload("read",10,10,1)
        t.check_workload("query",10,10,1)

    def test_link_fingerprint_binds_exact_addresses(self):
        key="ab"*32
        nonce="12"*16
        original=hmac.new(bytes.fromhex(key),("rb-link-v1:"+nonce+":10.1.2.3:10.1.2.4").encode(),hashlib.sha256).hexdigest()
        self.assertEqual(t.link_fingerprint(key,nonce,"10.1.2.4","10.1.2.3"),original)
        self.assertNotEqual(t.link_fingerprint(key,nonce,"10.1.2.5","10.1.2.3"),original)

    def test_admission_rechecks_route_and_rejects_mismatched_link(self):
        args=SimpleNamespace(local="10.1.2.4",peer="10.1.2.3",port=18090,sut="s",generator="g",
                             target_receipt="t",probe_receipt="p",key_file="k",hosted=False)
        key="ab"*32
        session={"nonce":"12"*16,"source_commit":"a"*40,"source_tree":"b"*40,
                 "host_receipt_sha256":{"sut":"c"*64,"generator":"d"*64}}
        fp=t.link_fingerprint(key,session["nonce"],args.local,args.peer)
        target={"link_session_fingerprint":fp}
        probe=dict(target)
        admission=t.Admission(args)
        with patch.object(t.link,"bind_session",return_value=session),patch.object(t.link,"route") as route, \
             patch.object(t.link,"receipt",side_effect=lambda path: (target,"e"*64) if path=="t" else (probe,"f"*64)), \
             patch.object(t.link,"secret",return_value=key),patch.object(t.link,"reconcile",return_value={"status":"PRIVATE_LINK_PAIR_REVIEW_REQUIRED"}):
            evidence=admission.validate(admission.origin)
            self.assertFalse(evidence["ranked_ready"])
            self.assertNotIn("10.1.2.3",str(evidence))
            route.assert_called_once_with(args.local,args.peer,False)
            with self.assertRaises(ValueError):
                admission.validate("http://10.1.2.5:18090")
            probe["link_session_fingerprint"]="0"*64
            with self.assertRaises(ValueError):
                admission.validate(admission.origin)

    def test_read_launcher_rejects_untrusted_context_before_fixture_access(self):
        for context in (object(),True,{"ranked_ready":False}):
            with self.assertRaises(ValueError):
                r.run("ruxbase","http://10.1.2.3:18090","nonexistent",0,10,10,1,True,remote_admission=context)

    def test_script_entrypoint_uses_canonical_admission(self):
        import runpy
        import sys
        argv=["remote_transport.py","--local","10.1.2.4","--peer","10.1.2.3","--port","18090",
              "--sut","s","--generator","g","--target-receipt","t","--probe-receipt","p",
              "--key-file","k","--dataset","d","--out","o","--platform","ruxbase",
              "--confirm-disposable","--confirm-trusted-private-network"]
        def launch(*args,**kwargs):
            self.assertIsInstance(kwargs["remote_admission"],t.Admission)
            return 0
        with patch.object(sys,"argv",argv),patch.object(r,"run",side_effect=launch),self.assertRaises(SystemExit) as ex:
            runpy.run_module("remote_transport",run_name="__main__")
        self.assertEqual(ex.exception.code,0)

    def test_mixed_requires_explicit_opt_in_and_supported_platform(self):
        for platform in ("ruxbase","supabase","trailbase"):
            t.check_workload("mixed",10,10,1,platform=platform,allow_mutations=True)
        for platform,allowed in (("appwrite",True),("ruxbase",False),(None,True)):
            with self.assertRaises(ValueError):
                t.check_workload("mixed",10,10,1,platform=platform,allow_mutations=allowed)
        with self.assertRaises(ValueError):
            t.check_workload("mixed",10,15,1,platform="ruxbase",allow_mutations=True)
