import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import dataset
import auth_probe
import auth_load
import remote_features as f
import remote_transport as t


class RemoteFeaturesTests(unittest.TestCase):
    def admission(self):
        return t.Admission(SimpleNamespace(local="10.1.2.4",peer="10.1.2.3",port=18090,
                                           trial_id="a"*32,allow_mutations=True))

    def test_auth_remote_origin_requires_explicit_admission(self):
        m={"profile":"small","post_count":200,"seed":42}
        with self.assertRaises(ValueError):
            auth_probe.probe("ruxbase","http://10.1.2.3:18090",m,0,0,"bench000@example.invalid","secret")
        adm=self.admission()
        with patch.object(adm,"validate",return_value={}),patch.object(auth_probe,"request") as send:
            with self.assertRaises(ValueError):
                auth_probe.probe("supabase",adm.origin,m,0,0,"bench000@example.invalid","secret",
                                 supabase_auth_origin="http://127.0.0.1:8090",remote_admission=adm)
            send.assert_not_called()

    def test_remote_ruxbase_auth_preserves_ordinary_probes(self):
        m={"profile":"small","post_count":200,"seed":42}
        row=next(dataset.rows("posts",200,42))
        identity={"id":"u00000000000000","email":"bench000@example.invalid","collectionName":"bench_users"}
        adm=self.admission()
        with patch.object(adm,"validate",return_value={}),patch.object(auth_probe,"request",
                side_effect=[(200,{"record":identity,"token":"ordinary"},1),(200,row,2),(404,None,1),(404,None,1)]) as send:
            out=auth_probe.probe("ruxbase",adm.origin,m,0,0,identity["email"],"secret",remote_admission=adm)
        self.assertEqual(out["status"],"DIAGNOSTIC_PASS")
        self.assertTrue(all(c.args[0]==adm.origin for c in send.call_args_list))
        self.assertNotIn("ordinary",str(out["login_ms"]))

    def test_appwrite_remote_adapter_never_accepts_setup_key(self):
        c=f.OrdinaryAppwrite(self.admission(),"rbbench-test")
        with patch.object(f,"http_call") as send:
            with self.assertRaises(ValueError):
                c.request("GET","/v1/account",key="privileged")
            with self.assertRaises(ValueError):
                c.request("GET","/v1/users")
            send.assert_not_called()

    def test_storage_paths_are_fixed_and_no_arbitrary_url(self):
        self.assertEqual(f.storage_path("appwrite",{"file_id":"f"+"1"*14}),
                         "/v1/storage/buckets/bench-protected/files/f"+"1"*14+"/download")
        self.assertEqual(f.storage_path("trailbase",{"record_id":"123"}),
                         "/api/records/v1/bench_files/123/file/payload")
        self.assertEqual(f.storage_path("supabase",{"file_id":"f"+"1"*14+".bin"}),
                         "/storage/v1/object/authenticated/bench-protected/t00000000000000/f"+"1"*14+".bin")
        for platform,item in (("appwrite",{"file_id":"../users"}),("trailbase",{"record_id":"0"}),
                              ("supabase",{"file_id":"https://example.invalid/x"})):
            with self.assertRaises(ValueError): f.storage_path(platform,item)

    def test_storage_download_rejects_wrong_bytes_or_leak(self):
        actors={"owner":"a","peer":"p","foreign":"b","anon":"n"}
        adm=self.admission()
        item={"file_id":"f"+"1"*14+".bin"}
        for replies in ([(200,b"bad",[],1)],[(200,f.DATA,[],1),(200,f.DATA,[],1),(200,f.DATA,[],1)]):
            with patch.object(f,"actor_checks"),patch.object(f,"http_call",side_effect=replies):
                with self.assertRaises(ValueError):
                    f.storage_download("supabase",adm,{},actors,item,{})
        with patch.object(f,"actor_checks"),patch.object(f,"http_call",
                side_effect=[(200,f.DATA,[],1),(200,f.DATA,[],1),(404,b"",[],1),(404,b"",[],1),(200,f.DATA,[],1)]):
            evidence={}
            f.storage_download("supabase",adm,{},actors,item,evidence)
            self.assertTrue(evidence["download_verified"])
            self.assertEqual(evidence["denied_downloads"],2)
            self.assertEqual(evidence["storage_lifecycle"],"NOT_RUN")

    def test_credential_file_permissions_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"creds"
            p.write_text(json.dumps({"owner":"secret"}))
            p.chmod(0o644)
            with self.assertRaises(ValueError): f.private_json(p)
            p.chmod(0o600)
            self.assertEqual(f.private_json(p),{"owner":"secret"})
            q=Path(tmp)/"alias"
            q.symlink_to(p)
            with self.assertRaises(OSError): f.private_json(q)

    def test_realtime_scope_and_opt_in(self):
        adm=self.admission()
        with patch.object(f,"actor_checks") as checks:
            with self.assertRaises(ValueError):
                f.realtime("appwrite",adm,{}, {}, {})
            adm.allow_mutations=False
            with self.assertRaises(ValueError):
                f.realtime("ruxbase",adm,{}, {}, {})
            checks.assert_not_called()

    def test_native_sse_exception_retains_incomplete_evidence(self):
        import live_features
        import seed_ruxbase
        evidence={}
        adm=self.admission()
        with patch.object(f,"actor_checks",return_value=[]),patch.object(live_features,"realtime",
                side_effect=seed_ruxbase.SeedError("private response")):
            with self.assertRaises(seed_ruxbase.SeedError):
                f.realtime("ruxbase",adm,{},{"owner":"a","foreign":"b"},evidence)
        self.assertEqual(evidence["status"],"INCOMPLETE")
        self.assertEqual(evidence["fixture_reuse"],"DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED")
        self.assertNotIn("private response",str(evidence))

    def test_supabase_remote_ws_exact_restore_and_anonymous_contract(self):
        from unittest.mock import MagicMock
        adm=self.admission()
        good=dict(status="DIAGNOSTIC_PASS",acknowledged_mutations=4,expected_pairs=6,received_pairs=6,
                  missing=0,duplicates=0,unexpected=0,restored_posts=2,
                  frames_by_subscriber={"A1":2,"A2":2,"B1":2,"anon":0},
                  ready_subscribers=3,ready_anonymous_observer=1,restore_expected_pairs=3,
                  restore_received_frames=3,restore_received_pairs=3,closed_subscribers=4,
                  stream_failures=[],topology="private_official_envoy_gateway")
        actors={"owner":"a","peer":"p","foreign":"b","anon":"n"}
        rows=list(dataset.rows("posts",200,42))[:2]
        for valid in (True,False):
            reply=dict(good)
            if not valid: reply["restore_received_pairs"]=2
            proc=MagicMock(returncode=0,stdout=json.dumps(reply))
            with patch.object(adm,"validate",return_value={}),patch.object(f,"actor_checks",return_value=rows), \
                 patch.object(f.subprocess,"run",return_value=proc) as call:
                out={}
                if valid:
                    f.realtime("supabase",adm,{},actors,out)
                    self.assertEqual(out["status"],"DIAGNOSTIC_PASS")
                    self.assertEqual(json.loads(call.call_args.kwargs["input"])["remote_origin"],adm.origin)
                    self.assertNotIn("HTTP_PROXY",call.call_args.kwargs["env"])
                else:
                    with self.assertRaises(ValueError): f.realtime("supabase",adm,{},actors,out)
                    self.assertNotEqual(out["status"],"DIAGNOSTIC_PASS")

    def test_storage_lifecycle_explicit_opt_in_and_rejects_accepted_negative(self):
        import remote_storage
        adm=self.admission()
        actors={"owner":"a","foreign":"b","project":"rbbench-test"}
        evidence={}
        adm.allow_mutations=False
        with patch.object(f,"http_call") as send:
            with self.assertRaises(ValueError): remote_storage.run("appwrite",adm,{},actors,evidence)
            send.assert_not_called()
        adm.allow_mutations=True
        with patch.object(f,"actor_checks"),patch.object(f,"http_call",side_effect=[(404,b"",[],1),(201,b"{}",[],1)]) as send:
            with self.assertRaises(ValueError): remote_storage.run("appwrite",adm,{},actors,evidence)
        self.assertEqual(send.call_count,2)
        self.assertEqual(evidence["negative_object_ids"],[remote_storage.identifier(adm.trial_id,"foreign")])
        self.assertEqual(evidence["independent_sut_verification"],"REQUIRED")
        self.assertEqual(evidence["fixture_reuse"],"DISCARD_UNLESS_INDEPENDENT_FULL_SCAN_VERIFIED")
        self.assertEqual(evidence["status"],"INCOMPLETE")

    def test_appwrite_storage_api_only_not_independent_cleanup(self):
        import remote_storage
        adm=self.admission()
        fid=remote_storage.identifier(adm.trial_id,"owner")
        acl=['read("user:u00000000000000")','delete("user:u00000000000000")']
        meta=json.dumps({"$id":fid,"sizeOriginal":len(f.DATA),"$permissions":acl}).encode()
        actors={"owner":"a","foreign":"b","project":"rbbench-test"}
        evidence={}
        replies=[(404,b"",[],1),(403,b"",[],1),(403,b"",[],1),(201,meta,[],1),(200,meta,[],1),
                 (403,b"",[],1),(200,meta,[],1),(403,b"",[],1),(200,meta,[],1),
                 (204,b"",[],1),(404,b"",[],1)]
        with patch.object(f,"actor_checks"),patch.object(f,"http_call",side_effect=replies) as send:
            def verified(*args):
                args[-1].update(download_verified=True,owner_download_ms=1,denied_downloads=2,file_bytes=len(f.DATA),
                                file_sha256=remote_storage.hashlib.sha256(f.DATA).hexdigest())
                return Mock(side_effect=[(200,f.DATA,[],1),(200,f.DATA,[],1),(404,b"",[],1)])
            with patch.object(f,"storage_download",side_effect=verified):
                remote_storage.run("appwrite",adm,{},actors,evidence)
        self.assertEqual(evidence["status"],"API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED")
        self.assertEqual(evidence["independent_sut_verification"],"REQUIRED")
        self.assertEqual(evidence["deleted"],1)
        self.assertFalse(any("X-Appwrite-Key" in c.args[3] for c in send.call_args_list))
