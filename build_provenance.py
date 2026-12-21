#!/usr/bin/env python3
"""Bounded hosted diagnostics of local build and official native release identity."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import http.client

import sources
import native_runtime

ARCHIVE_SHA=native_runtime.ARCHIVE_SHA256
TRAIL_COMMIT="5dcb802305af8a62e930613d14489ce4f83a463d"
RELEASE_ID=476523861
ASSET_ID=859927568
ASSET_SIZE=30656753
ASSET_NAME="trailbase_v0.37.5_x86_64_linux.zip"
ASSET_URL="https://github.com/trailbaseio/trailbase/releases/download/v0.37.5/"+ASSET_NAME
API="https://api.github.com/repos/trailbaseio/trailbase/"
IMAGE=re.compile(r"sha256:[a-f0-9]{64}")


def require(ok,msg):
    if not ok:
        raise ValueError(msg)


def is_hosted():
    return os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"


def hosted():
    require(is_hosted(), "fresh hosted runner required")


def cmd(args,timeout=20,cwd=None):
    result=subprocess.run(args,cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                          check=False,timeout=timeout)
    require(result.returncode==0,"build identity command failed")
    return result.stdout.strip()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def base_images(raw):
    lines=[line.strip() for line in raw.splitlines() if re.match(r"^\s*FROM\s",line,re.I)]
    require(len(lines)==2,"unexpected build stage count")
    result=[]
    for line,repo in zip(lines,("golang","debian")):
        m=re.fullmatch(r"FROM ("+repo+r":[A-Za-z0-9_.-]+@sha256:[a-f0-9]{64})(?: AS [a-zA-Z0-9_-]+)?",line,re.I)
        require(m is not None,"unpinned or unexpected base image")
        result.append(m[1])
    return result


def binary_hash(raw):
    m=re.fullmatch(r"([a-f0-9]{64})  /usr/local/bin/ruxbase\s*",raw)
    require(m is not None,"invalid binary digest output")
    return m[1]


def check_binding(build,image,binary,revision):
    require(image==build["image_id"] and binary==build["binary_sha256"]
            and revision==build["source_commit"],"running build identity mismatch")


def write(out,value):
    with os.fdopen(os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
        json.dump(value,f,indent=2,allow_nan=False)
    print(json.dumps(value,indent=2,allow_nan=False))


def checked_source(checkout, lock_path=None):
    verified=sources.verify_source("ruxbase",checkout,lock_path)
    require(not sources.git(checkout,"ls-files","--others","--ignored","--exclude-standard"),
            "ignored build inputs present")
    return verified


def build(checkout,deployment,lock_path=None):
    hosted()
    checkout=Path(checkout).resolve(strict=True)
    deployment=Path(deployment).resolve(strict=True)
    result={"kind":"RUXBASE_LOCAL_BUILD_OBSERVATION","status":"INCOMPLETE","ranked_ready":False,
            "reproducible_build":"NOT_ESTABLISHED","signed_attestation":"NOT_ESTABLISHED",
            "mutable_package_resolution":"PRESENT"}
    try:
        source=checked_source(checkout,lock_path)
        model=json.loads((deployment/"compose.json").read_text())
        prep=json.loads((deployment/"receipt.json").read_text())
        app=model["services"]["app"]
        require(prep["source_commit"]==source["commit"] and prep["source_tree"]==source["tree"]
                and prep["compose_sha256"]==sha(deployment/"compose.json"),"deployment identity mismatch")
        require(app["build"]=={"context":str(checkout),"dockerfile":"Dockerfile",
                              "args":{"RUXBASE_SOURCE_REVISION":source["commit"]}},"unexpected build inputs")
        image=app["image"]
        require(re.fullmatch(r"rbbench-[a-f0-9]{12}-app:[a-f0-9]{12}",image) is not None,
                "unexpected local image reference")
        hashes={name:sha(checkout/name) for name in ("Dockerfile",".dockerignore","go.mod","go.sum")}
        result.update(source_commit=source["commit"],source_tree=source["tree"],input_sha256=hashes,
                      base_images=base_images((checkout/"Dockerfile").read_text()),
                      compose_sha256=prep["compose_sha256"],image_ref=image)
        cmd(["docker","compose","--env-file",".env","-f","compose.json","build","app"],300,deployment)
        require(checked_source(checkout,lock_path)==source and hashes=={name:sha(checkout/name) for name in hashes}
                and sha(deployment/"compose.json")==prep["compose_sha256"],"build inputs changed")
        identity=cmd(["docker","image","inspect","--format","{{.Id}}",image])
        revision=cmd(["docker","image","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}',image])
        require(IMAGE.fullmatch(identity) and revision==source["commit"],"image build revision mismatch")
        binary=binary_hash(cmd(["docker","run","--rm","--network","none","--read-only",
                                "--entrypoint","sha256sum",identity,"/usr/local/bin/ruxbase"],30))
        require(cmd(["docker","image","inspect","--format","{{.Id}}",image])==identity,"image tag changed")
        result.update(image_id=identity,binary_sha256=binary,status="BUILD_OBSERVED_REVIEW_REQUIRED")
    finally:
        write(deployment/"build-provenance.json",result)
    return result


def local_observation(deployment,lock_path=None):
    """Generation record for an authorized local diagnostic stack. It needs no GitHub-hosted build
    artifact: the running container is bound to the pinned source revision by image label, binary
    digest and start time. Two observations, before and after a workload, must match."""
    require(not is_hosted(),"local observation is for authorized local diagnostics only")
    deployment=Path(deployment).resolve(strict=True)
    cid=cmd(["docker","compose","--env-file",".env","-f","compose.json","ps","-q","app"],cwd=deployment)
    require(re.fullmatch(r"[a-f0-9]{64}",cid),"expected one running app")
    image=cmd(["docker","inspect","--format","{{.Image}}",cid])
    started=cmd(["docker","inspect","--format","{{.State.StartedAt}}",cid])
    require(re.fullmatch(r"\d{4}-\d\d-\d\dT[0-9:.]+Z",started),"invalid container generation")
    revision=cmd(["docker","image","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}',image])
    pin=sources.load_lock(lock_path)["platforms"]["ruxbase"]
    require(revision==pin["commit"],"image revision does not match the pinned source")
    binary=binary_hash(cmd(["docker","exec",cid,"sha256sum","/usr/local/bin/ruxbase"]))
    return {"container_id":cid,"image_id":image,"binary_sha256":binary,"source_commit":revision,"started_at":started}


def check_generation(before,after):
    for key in ("container_id","image_id","binary_sha256","source_commit","started_at"):
        require(before[key]==after[key],"running build generation changed")


def running(deployment,observation):
    hosted()
    deployment=Path(deployment)
    build=json.loads((deployment/"build-provenance.json").read_text())
    require(build["status"]=="BUILD_OBSERVED_REVIEW_REQUIRED" and build["ranked_ready"] is False
            and build["compose_sha256"]==sha(deployment/"compose.json"),"build receipt mismatch")
    entry=observation["inventory"]["services"]["app"]
    cid=entry["container_id"]
    require(re.fullmatch(r"[a-f0-9]{64}",cid),"invalid container identity")
    started=cmd(["docker","inspect","--format","{{.State.StartedAt}}",cid])
    require(re.fullmatch(r"\d{4}-\d\d-\d\dT[0-9:.]+Z",started),"invalid container generation")
    image=cmd(["docker","inspect","--format","{{.Image}}",cid])
    revision=cmd(["docker","image","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}',image])
    binary=binary_hash(cmd(["docker","exec",cid,"sha256sum","/usr/local/bin/ruxbase"]))
    check_binding(build,image,binary,revision)
    require(image==entry["image_id"] and cmd(["docker","inspect","--format","{{.Image}}",cid])==image,
            "runtime image changed")
    require(cmd(["docker","inspect","--format","{{.State.StartedAt}}",cid])==started,"container generation changed")
    return {**build,"status":"RUNNING_BUILD_BOUND_REVIEW_REQUIRED","runtime_binary_match":True,
            "container_id":cid,"started_at":started}


def pre_workload(deployment):
    hosted()
    deployment=Path(deployment)
    cid=cmd(["docker","compose","--env-file",".env","-f","compose.json","ps","-q","app"],cwd=deployment)
    require(re.fullmatch(r"[a-f0-9]{64}",cid),"expected one running app")
    image=cmd(["docker","inspect","--format","{{.Image}}",cid])
    result=running(deployment,{"inventory":{"services":{"app":{"container_id":cid,"image_id":image}}}})
    write(deployment/"running-build-before.json",result)
    return result


def release_identity(release,tag):
    require(release["id"]==RELEASE_ID and release["tag_name"]=="v0.37.5" and release["draft"] is False,
            "release identity mismatch")
    require(tag["ref"]=="refs/tags/v0.37.5" and tag["object"]=={"type":"commit","sha":TRAIL_COMMIT}
            or tag["ref"]=="refs/tags/v0.37.5" and tag["object"].get("type")=="commit"
            and tag["object"].get("sha")==TRAIL_COMMIT,"release tag mismatch")
    assets=[a for a in release["assets"] if a["name"]==ASSET_NAME]
    require(len(assets)==1,"ambiguous release asset")
    a=assets[0]
    require(a["id"]==ASSET_ID and a["size"]==ASSET_SIZE and a["digest"]=="sha256:"+ARCHIVE_SHA
            and a["browser_download_url"]==ASSET_URL,"release asset identity mismatch")
    return {"kind":"TRAILBASE_RELEASE_METADATA","status":"RELEASE_METADATA_MATCH_REVIEW_REQUIRED",
            "ranked_ready":False,"release_id":RELEASE_ID,"asset_id":ASSET_ID,"asset_size":ASSET_SIZE,
            "asset_sha256":ARCHIVE_SHA,"source_commit":TRAIL_COMMIT,"signed_attestation":"NOT_ESTABLISHED"}


class ReleaseAPIError(ValueError):
    def __init__(self,status,category):
        super().__init__("release metadata request failed")
        self.status=status
        self.category=category


def api(path):
    require(path in ("releases/tags/v0.37.5","git/ref/tags/v0.37.5"),"unknown API path")
    headers={"Accept":"application/vnd.github+json","User-Agent":"ruxbase-benchmark-provenance",
             "X-GitHub-Api-Version":"2022-11-28"}
    token=os.environ.get("BENCH_RELEASE_READ_TOKEN")
    if token is not None:
        # Bearer credentials are opaque. RFC 6750 b64token grammar permits
        # punctuation and padding; do not assume a fixed GitHub token prefix
        # or legacy token length. Strict ASCII grammar prevents header injection.
        require(1<=len(token)<=16384 and re.fullmatch(r"[A-Za-z0-9._~+/\x2d]+=*",token) is not None,
                "invalid release read token")
        headers["Authorization"]="Bearer "+token
    # Fixed TLS endpoint, no proxies, redirects, or automatic retries.
    conn=http.client.HTTPSConnection("api.github.com",timeout=15)
    try:
        conn.request("GET","/repos/trailbaseio/trailbase/"+path,headers=headers)
        resp=conn.getresponse()
        if resp.status!=200:
            category=("RATE_LIMIT" if resp.status==429 or
                      (resp.status==403 and (resp.getheader("X-RateLimit-Remaining")=="0" or
                                            resp.getheader("Retry-After") is not None))
                      else "HTTP_FAILURE")
            raise ReleaseAPIError(resp.status,category)
        data=resp.read(1024*1024+1)
        require(len(data)<=1024*1024,"oversized release metadata")
        return json.loads(data)
    finally:
        conn.close()


def release(out):
    result={"kind":"TRAILBASE_RELEASE_METADATA","status":"INCOMPLETE","ranked_ready":False,
            "signed_attestation":"NOT_ESTABLISHED"}
    stage="RELEASE_GET"
    try:
        metadata=api("releases/tags/v0.37.5")
        stage="TAG_GET"
        tag=api("git/ref/tags/v0.37.5")
        stage="IDENTITY_COMPARE"
        result=release_identity(metadata,tag)
    except ReleaseAPIError as exc:
        result.update(failure_class=exc.category,http_status=exc.status,failure_stage=stage)
    except (ValueError,OSError,KeyError,TypeError,http.client.HTTPException) as exc:
        # Fixed allowlist only. Never expose exception strings, header values,
        # request objects, response bodies or token length.
        reasons={"invalid release read token":"TOKEN_HEADER_INVALID",
                 "oversized release metadata":"METADATA_TOO_LARGE",
                 "release identity mismatch":"RELEASE_IDENTITY_MISMATCH",
                 "release tag mismatch":"TAG_IDENTITY_MISMATCH",
                 "ambiguous release asset":"ASSET_CARDINALITY_MISMATCH",
                 "release asset identity mismatch":"ASSET_IDENTITY_MISMATCH"}
        reason=("METADATA_SCHEMA_INVALID" if isinstance(exc,(KeyError,TypeError,json.JSONDecodeError))
                else reasons.get(str(exc),"UNCLASSIFIED_VALUE_ERROR") if type(exc) is ValueError
                else "TRANSPORT_FAILURE")
        result.update(failure_class=type(exc).__name__,failure_stage=stage,failure_reason=reason)
    write(out,result)
    return 0 if result["status"]=="RELEASE_METADATA_MATCH_REVIEW_REQUIRED" else 2


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest="mode",required=True)
    b=subs.add_parser("build")
    b.add_argument("--checkout",required=True)
    b.add_argument("--deployment",required=True)
    b.add_argument("--source-lock",help="selected source lock; default is the canonical lock")
    pre=subs.add_parser("pre-workload")
    pre.add_argument("--deployment",required=True)
    t=subs.add_parser("release")
    t.add_argument("--out",required=True)
    a=parser.parse_args()
    hosted()
    if a.mode=="build":
        build(a.checkout,a.deployment,a.source_lock)
    elif a.mode=="pre-workload":
        pre_workload(a.deployment)
    else:
        raise SystemExit(release(a.out))


if __name__=="__main__":
    main()
