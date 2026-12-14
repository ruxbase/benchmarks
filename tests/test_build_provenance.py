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

    def test_release_api_token_fixed_tls_endpoint(self):
        import os
        token="ghs_"+"x"*36
        with patch.dict(os.environ,{"BENCH_RELEASE_READ_TOKEN":token},clear=True),patch.object(p.http.client,"HTTPSConnection") as ctor:
            conn=ctor.return_value
            response=conn.getresponse.return_value
            response.status=200
            response.read.return_value=b'{"id":1}'
            self.assertEqual(p.api("releases/tags/v0.37.5"),{"id":1})
            ctor.assert_called_once_with("api.github.com",timeout=15)
            self.assertEqual(conn.request.call_args.args,("GET","/repos/trailbaseio/trailbase/releases/tags/v0.37.5"))
            self.assertEqual(conn.request.call_args.kwargs["headers"]["Authorization"],"Bearer "+token)
            conn.close.assert_called_once()

    def test_release_api_refuses_redirect_and_rate_limit(self):
        import os
        with patch.dict(os.environ,{},clear=True),patch.object(p.http.client,"HTTPSConnection") as ctor:
            conn=ctor.return_value
            response=conn.getresponse.return_value
            for code,category in ((302,"HTTP_FAILURE"),(403,"RATE_LIMIT"),(429,"RATE_LIMIT")):
                response.status=code
                response.getheader.return_value="0"
                with self.assertRaises(p.ReleaseAPIError) as caught:
                    p.api("git/ref/tags/v0.37.5")
                self.assertEqual(caught.exception.category,category)
            self.assertEqual(conn.request.call_count,3)
            response.read.assert_not_called()
            self.assertNotIn("Authorization",conn.request.call_args.kwargs["headers"])
        with patch.object(p.http.client,"HTTPSConnection") as ctor:
            with self.assertRaises(ValueError):
                p.api("https://example.invalid")
            ctor.assert_not_called()

    def test_failed_release_writes_sanitized_receipt(self):
        import tempfile
        import json
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"receipt.json"
            with patch.object(p,"api",side_effect=p.ReleaseAPIError(403,"RATE_LIMIT")):
                self.assertEqual(p.release(out),2)
            result=json.loads(out.read_text())
            self.assertEqual(result["status"],"INCOMPLETE")
            self.assertEqual(result["failure_class"],"RATE_LIMIT")
            self.assertEqual(result["http_status"],403)
            self.assertFalse(result["ranked_ready"])

    def test_opaque_bearer_token_formats_and_header_injection(self):
        import os
        # Synthetic JWT-like and long tokens; never inspect real CI credentials.
        tokens=("ghs_"+"x"*36,"ghs_"+("x"*600)+"."+"y-z_~+/=",
                "eyJhbGciOiJIUzI1NiJ9."+("a"*900)+".signature")
        for token in tokens:
            with self.subTest(length=len(token)),patch.dict(os.environ,{"BENCH_RELEASE_READ_TOKEN":token},clear=True),patch.object(p.http.client,"HTTPSConnection") as ctor:
                conn=ctor.return_value
                conn.getresponse.return_value.status=200
                conn.getresponse.return_value.read.return_value=b'{"id":1}'
                self.assertEqual(p.api("releases/tags/v0.37.5"),{"id":1})
                self.assertEqual(conn.request.call_args.kwargs["headers"]["Authorization"],"Bearer "+token)
        for token in ("","abc\r\nX-Injected: true","token with spaces","x"*16385,"abc\x00def"):
            with patch.dict(os.environ,{"BENCH_RELEASE_READ_TOKEN":token},clear=True),patch.object(p.http.client,"HTTPSConnection") as ctor:
                with self.assertRaises(ValueError):
                    p.api("releases/tags/v0.37.5")
                ctor.assert_not_called()

    def test_release_failure_stage_and_fixed_reason(self):
        import tempfile
        import json
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            for i,(effect,stage,reason) in enumerate((
                ([ValueError("invalid release read token")],"RELEASE_GET","TOKEN_HEADER_INVALID"),
                ([{},ValueError("secret not for logs")],"TAG_GET","UNCLASSIFIED_VALUE_ERROR"),
                ([{},{}],"IDENTITY_COMPARE","METADATA_SCHEMA_INVALID"))):
                out=Path(tmp)/str(i)
                with patch.object(p,"api",side_effect=effect):
                    self.assertEqual(p.release(out),2)
                result=json.loads(out.read_text())
                self.assertEqual(result["failure_stage"],stage)
                self.assertEqual(result["failure_reason"],reason)
                self.assertNotIn("secret not for logs",out.read_text())
                self.assertFalse(result["ranked_ready"])
