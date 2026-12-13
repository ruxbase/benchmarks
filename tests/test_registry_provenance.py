import hashlib
import json
import unittest
import registry_provenance as p


def raw(value):
    return json.dumps(value,separators=(",",":")).encode()


def fixture(index=True):
    cfg=raw({"os":"linux","architecture":"amd64","config":{}})
    manifest=raw({"schemaVersion":2,"mediaType":p.OCI_MANIFEST,
                  "config":{"digest":p.digest(cfg),"size":len(cfg),"mediaType":"application/vnd.oci.image.config.v1+json"},
                  "layers":[]})
    root=raw({"schemaVersion":2,"mediaType":p.OCI_INDEX,"manifests":[
        {"digest":p.digest(manifest),"size":len(manifest),"mediaType":p.OCI_MANIFEST,
         "platform":{"os":"linux","architecture":"amd64"}}]}) if index else manifest
    repo="supabase/gotrue"
    reference=repo+":v1"
    mapping={(reference,False):root,(repo+"@"+p.digest(manifest),False):manifest,
             (repo+"@"+p.digest(manifest),True):cfg}
    return repo,reference,root,manifest,cfg,mapping


class RegistryTests(unittest.TestCase):
    def test_exact_index_manifest_config_chain(self):
        repo,ref,root,manifest,cfg,m=fixture()
        actual=p.resolve(ref,lambda ref,config=False:m[(ref,config)])
        self.assertEqual(actual["root_digest"],p.digest(root))
        self.assertEqual(actual["platform_manifest_digest"],p.digest(manifest))
        self.assertEqual(actual["config_digest"],p.digest(cfg))
        self.assertTrue(p.matches({"image_id":p.digest(cfg),"repo_digests":[repo+"@"+p.digest(root)]},actual))
        self.assertTrue(p.matches({"image_id":p.digest(cfg),"repo_digests":[repo+"@"+p.digest(manifest)]},actual))
        self.assertFalse(p.matches({"image_id":p.digest(cfg),"repo_digests":[repo+"@"+p.digest(cfg)]},actual))
        self.assertFalse(p.matches({"image_id":p.digest(cfg),"repo_digests":["wrong/repo@"+p.digest(root)]},actual))

    def test_single_manifest_and_pinned_digest(self):
        repo,ref,root,manifest,cfg,m=fixture(False)
        pinned=ref+"@"+p.digest(root)
        m[(repo+"@"+p.digest(root),False)]=root
        actual=p.resolve(pinned,lambda ref,config=False:m[(ref,config)])
        self.assertEqual(actual["root_digest"],actual["platform_manifest_digest"])

    def test_digest_or_size_mismatch_fails_closed(self):
        repo,ref,root,manifest,cfg,m=fixture()
        m[(repo+"@"+p.digest(manifest),False)]=manifest+b" "
        with self.assertRaises(ValueError):
            p.resolve(ref,lambda ref,config=False:m[(ref,config)])
        repo,ref,root,manifest,cfg,m=fixture()
        m[(repo+"@"+p.digest(manifest),True)]=cfg+b" "
        with self.assertRaises(ValueError):
            p.resolve(ref,lambda ref,config=False:m[(ref,config)])

    def test_ambiguous_or_missing_platform_rejected(self):
        repo,ref,root,manifest,cfg,m=fixture()
        for manifests in ([],json.loads(root)["manifests"]*2):
            obj=json.loads(root)
            obj["manifests"]=manifests
            m[(ref,False)]=raw(obj)
            with self.assertRaises(ValueError):
                p.resolve(ref,lambda ref,config=False:m[(ref,config)])

    def test_config_platform_mismatch_rejected(self):
        repo,ref,root,manifest,cfg,m=fixture(False)
        wrong=raw({"os":"linux","architecture":"arm64"})
        obj=json.loads(manifest)
        obj["config"].update(digest=p.digest(wrong),size=len(wrong))
        manifest=raw(obj)
        m[(ref,False)]=manifest
        m[(repo+"@"+p.digest(manifest),True)]=wrong
        with self.assertRaises(ValueError):
            p.resolve(ref,lambda ref,config=False:m[(ref,config)])

    def test_external_and_local_reference_rejected(self):
        for ref in ("https://evil.example/image:tag","evil.example/image:tag","rbbench-local:tag",
                    "supabase/gotrue","supabase/gotrue:bad?","ghcr.io/other/project:tag"):
            with self.subTest(ref=ref),self.assertRaises(ValueError):
                p.split_ref(ref)

    def test_current_ledger_exact_scope(self):
        ledger=p.load_ledger()
        self.assertEqual(sum(len(v.get("services",{})) for v in ledger["platforms"].values()),33)
        self.assertEqual(sum(not e["local_build"] for v in ledger["platforms"].values()
                             for e in v.get("services",{}).values()),32)

    def test_containerd_target_requires_selected_manifest(self):
        repo,ref,root,manifest,cfg,m=fixture()
        chain=p.resolve(ref,lambda ref,config=False:m[(ref,config)])
        entry={"image_id":p.digest(root),"repo_digests":[repo+"@"+p.digest(root)]}
        desc={"digest":p.digest(manifest),"mediaType":p.OCI_MANIFEST,"size":len(manifest),
              "platform":{"os":"linux","architecture":"amd64"}}
        self.assertFalse(p.matches(entry,chain))
        self.assertEqual(p.runtime_binding(entry,chain,desc),"PLATFORM_MANIFEST_MATCH")
        for bad in (None,dict(desc,digest=p.digest(root)),dict(desc,platform={"os":"linux","architecture":"arm64"}),
                    dict(desc,mediaType=p.OCI_INDEX)):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                p.runtime_binding(entry,chain,bad)
        with self.assertRaises(ValueError):
            p.runtime_binding(dict(entry,repo_digests=["wrong/repo@"+p.digest(root)]),chain,desc)

    def test_legacy_config_and_conflicting_descriptor(self):
        repo,ref,root,manifest,cfg,m=fixture()
        chain=p.resolve(ref,lambda ref,config=False:m[(ref,config)])
        entry={"image_id":p.digest(cfg),"repo_digests":[repo+"@"+p.digest(root)]}
        self.assertEqual(p.runtime_binding(entry,chain,None),"LEGACY_CONFIG_MATCH")
        with self.assertRaises(ValueError):
            p.runtime_binding(entry,chain,{"digest":p.digest(root),"mediaType":p.OCI_INDEX,"size":1})

    def test_candidate_preserves_historical_mismatches(self):
        value=p.load_chain_candidate()
        self.assertEqual(len(value["services"]),32)
        self.assertEqual(value["historical_mismatches"],32)
        self.assertFalse(value["ranked_ready"])
