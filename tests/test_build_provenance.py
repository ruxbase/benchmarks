import unittest
from unittest.mock import patch
import build_provenance as p


class BuildProvenanceTests(unittest.TestCase):
    def test_pinned_base_inventory(self):
        raw="FROM golang:1.27.4-trixie@sha256:"+"a"*64+" AS build\nFROM debian:trixie-slim@sha256:"+"b"*64+"\n"
        self.assertEqual(len(p.base_images(raw)),2)
        for invalid in ("FROM golang:latest\nFROM debian:latest",raw+"FROM alpine:latest",raw.replace("golang:","other:")):
            with self.assertRaises(ValueError):
                p.base_images(invalid)

    def test_binary_hash_parser(self):
        line="a"*64+"  /usr/local/bin/ruxbase\n"
        self.assertEqual(p.binary_hash(line),"a"*64)
        for bad in ("",line+line,line.replace("ruxbase","other")):
            with self.assertRaises(ValueError):
                p.binary_hash(bad)

    def test_release_metadata_requires_exact_asset_and_tag(self):
        asset={"id":p.ASSET_ID,"name":p.ASSET_NAME,"digest":"sha256:"+p.ARCHIVE_SHA,
               "size":p.ASSET_SIZE,"browser_download_url":p.ASSET_URL}
        release={"id":p.RELEASE_ID,"tag_name":"v0.37.5","draft":False,"assets":[asset]}
        tag={"ref":"refs/tags/v0.37.5","object":{"type":"commit","sha":p.TRAIL_COMMIT}}
        self.assertEqual(p.release_identity(release,tag)["asset_sha256"],p.ARCHIVE_SHA)
        for bad in (dict(asset,digest=None),dict(asset,id=1),dict(asset,size=1)):
            with self.assertRaises(ValueError):
                p.release_identity(dict(release,assets=[bad]),tag)
        with self.assertRaises(ValueError):
            p.release_identity(release,dict(tag,object={"type":"commit","sha":"0"*40}))

    def test_running_binary_binding(self):
        build={"image_id":"sha256:"+"a"*64,"binary_sha256":"b"*64,"source_commit":"c"*40}
        p.check_binding(build,build["image_id"],build["binary_sha256"],build["source_commit"])
        for args in (("sha256:"+"d"*64,"b"*64,"c"*40),("sha256:"+"a"*64,"d"*64,"c"*40),("sha256:"+"a"*64,"b"*64,"d"*40)):
            with self.assertRaises(ValueError):
                p.check_binding(build,*args)

    def test_pre_workload_binding_must_match_final_generation(self):
        first={"container_id":"a"*64,"image_id":"sha256:"+"b"*64,"binary_sha256":"c"*64,
               "source_commit":"d"*40,"started_at":"2026-12-13T00:00:00Z"}
        p.check_generation(first,dict(first))
        for key in first:
            with self.subTest(key=key),self.assertRaises(ValueError):
                p.check_generation(first,dict(first,**{key:"changed"}))
