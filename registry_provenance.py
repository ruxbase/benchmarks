#!/usr/bin/env python3
"""Read-only registry manifest/config chain verification for Phase 03B observations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

ROOT=Path(__file__).resolve().parent
LEDGER=ROOT/"configs/runtime-observations-phase03.json"
CAP=420
MAX_RAW=4*1024*1024
DIGEST=re.compile(r"sha256:[a-f0-9]{64}")
OCI_INDEX="application/vnd.oci.image.index.v1+json"
DOCKER_INDEX="application/vnd.docker.distribution.manifest.list.v2+json"
OCI_MANIFEST="application/vnd.oci.image.manifest.v1+json"
DOCKER_MANIFEST="application/vnd.docker.distribution.manifest.v2+json"
CONFIG_TYPES={"application/vnd.oci.image.config.v1+json","application/vnd.docker.container.image.v1+json"}
# Exact public repository namespaces, not arbitrary remote locations.
NAMESPACES={"supabase","postgrest","envoyproxy","pgvector","appwrite","clickhouse","openruntimes"}
GHCR_PREFIXES=("ghcr.io/imgproxy/","ghcr.io/appwrite/","ghcr.io/open-runtimes/")


def require(ok,message):
    if not ok:
        raise ValueError(message)


def digest(raw):
    require(isinstance(raw,bytes) and 0<len(raw)<=MAX_RAW,"invalid registry response size")
    return "sha256:"+hashlib.sha256(raw).hexdigest()


def split_ref(ref):
    require(isinstance(ref,str) and len(ref)<=256,"invalid image reference")
    m=re.fullmatch(r"([a-z0-9][a-z0-9._/-]*)(?::([A-Za-z0-9_][A-Za-z0-9_.-]{0,127}))?(?:@(sha256:[a-f0-9]{64}))?",ref)
    require(m is not None,"invalid image reference")
    repo,tag,pinned=m.groups()
    require(tag or pinned,"explicit tag or digest required")
    require(all(x not in ("",".","..") for x in repo.split("/")),"invalid repository path")
    require(repo in ("redis","traefik") or (repo.count("/")==1 and repo.split("/")[0] in NAMESPACES)
            or any(repo.startswith(prefix) and len(repo)>len(prefix) for prefix in GHCR_PREFIXES),
            "repository outside public benchmark scope")
    return repo,tag,pinned


def obj(raw):
    digest(raw)
    value=json.loads(raw)
    require(isinstance(value,dict),"invalid registry JSON")
    return value


def descriptor(value,types):
    require(isinstance(value,dict) and value.get("mediaType") in types
            and isinstance(value.get("digest"),str) and DIGEST.fullmatch(value["digest"])
            and type(value.get("size")) is int and 0<value["size"]<=MAX_RAW,"invalid descriptor")
    return value


def verify_blob(raw,desc):
    require(digest(raw)==desc["digest"] and len(raw)==desc["size"],"registry descriptor mismatch")


def resolve(reference,fetch):
    repo,tag,pinned=split_ref(reference)
    # Explicit digest references are fetched by digest, not by mutable tag.
    root_ref=repo+"@"+pinned if pinned else repo+":"+tag
    root=fetch(root_ref,False)
    root_hash=digest(root)
    require(pinned is None or root_hash==pinned,"pinned root digest mismatch")
    root_obj=obj(root)
    require(root_obj.get("schemaVersion")==2,"unsupported registry schema")
    kind=root_obj.get("mediaType")
    if kind in (OCI_INDEX,DOCKER_INDEX):
        manifests=root_obj.get("manifests")
        require(isinstance(manifests,list),"invalid image index")
        candidates=[d for d in manifests if isinstance(d,dict) and isinstance(d.get("platform"),dict)
                    and d["platform"].get("os")=="linux" and d["platform"].get("architecture")=="amd64"
                    and d["platform"].get("variant") in (None,"","v1")]
        require(len(candidates)==1,"ambiguous or missing linux/amd64 platform")
        desc=descriptor(candidates[0],{OCI_MANIFEST,DOCKER_MANIFEST})
        manifest=fetch(repo+"@"+desc["digest"],False)
        verify_blob(manifest,desc)
    else:
        require(kind in (OCI_MANIFEST,DOCKER_MANIFEST),"unsupported root media type")
        manifest=root
    manifest_hash=digest(manifest)
    parsed=obj(manifest)
    require(parsed.get("schemaVersion")==2 and parsed.get("mediaType") in (OCI_MANIFEST,DOCKER_MANIFEST),
            "invalid platform manifest")
    config=descriptor(parsed.get("config"),CONFIG_TYPES)
    config_raw=fetch(repo+"@"+manifest_hash,True)
    verify_blob(config_raw,config)
    cfg=obj(config_raw)
    require(cfg.get("os")=="linux" and cfg.get("architecture")=="amd64","config platform mismatch")
    return {"repository":repo,"root_digest":root_hash,"platform_manifest_digest":manifest_hash,
            "config_digest":config["digest"],"platform":"linux/amd64","root_media_type":kind}


def matches(observation,resolved):
    repo=resolved["repository"]
    digests=observation["repo_digests"]
    return observation["image_id"]==resolved["config_digest"] and any(
        ref in digests for ref in (repo+"@"+resolved["root_digest"],repo+"@"+resolved["platform_manifest_digest"]))


def load_ledger():
    value=json.loads(LEDGER.read_bytes())
    require(value.get("schema")==1 and value.get("ranked_ready") is False
            and value.get("status")=="OBSERVED_REVIEW_REQUIRED","invalid observation ledger")
    platforms=value["platforms"]
    require(set(platforms)=={"ruxbase","supabase","appwrite","trailbase"},"platform scope mismatch")
    for name,count in (("ruxbase",2),("supabase",11),("appwrite",20)):
        entries=platforms[name]["services"]
        require(len(entries)==count and platforms[name]["kind"]=="docker","service scope mismatch")
        for service,entry in entries.items():
            require(re.fullmatch(r"[a-z0-9_.-]+",service) and type(entry["local_build"]) is bool
                    and isinstance(entry["image_id"],str) and DIGEST.fullmatch(entry["image_id"])
                    and isinstance(entry["repo_digests"],list)
                    and all(isinstance(d,str) and re.fullmatch(r"[a-zA-Z0-9._/-]+@sha256:[a-f0-9]{64}",d)
                            for d in entry["repo_digests"]),"invalid observation")
            require(entry["local_build"]==(name=="ruxbase" and service=="app"),"unexpected local build")
            if not entry["local_build"]:
                split_ref(entry["requested_image"])
    require(platforms["trailbase"]["kind"]=="native" and platforms["trailbase"]["archive_binary_match"] is True,
            "missing native observation")
    return value


def fetcher(deadline):
    def fetch(ref,config=False):
        split_ref(ref)
        remaining=deadline-time.monotonic()
        require(remaining>1,"registry deadline exceeded")
        cmd=["skopeo","--override-os","linux","--override-arch","amd64","inspect","--raw"]
        if config:
            cmd.append("--config")
        # No auth material or raw registry responses in receipts; no image layers pulled.
        proc=subprocess.run(cmd+["docker://"+ref],stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                            timeout=min(25,remaining),check=False)
        require(proc.returncode==0,"registry request failed")
        digest(proc.stdout)
        return proc.stdout
    return fetch


def run(out):
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "fresh hosted CI required")
    ledger=load_ledger()
    started=time.monotonic()
    fetch=fetcher(started+CAP)
    cache={}
    result={"kind":"REGISTRY_PROVENANCE_DIAGNOSTIC","status":"INCOMPLETE","ranked_ready":False,
            "ledger_sha256":hashlib.sha256(LEDGER.read_bytes()).hexdigest(),
            "observed_candidate":ledger["benchmark_candidate"],"platform":"linux/amd64",
            "registry_chain_verified":0,"observation_matches":0,"observation_mismatches":0,"unresolved":0,
            "local_build_provenance":"NOT_ESTABLISHED","native_release_provenance":"NOT_ESTABLISHED",
            "services":{},"cap_seconds":CAP}
    try:
        for name,platform in ledger["platforms"].items():
            for service,entry in sorted(platform.get("services",{}).items()):
                key=name+"/"+service
                if entry["local_build"]:
                    result["services"][key]={"status":"LOCAL_BUILD_PROVENANCE_REQUIRED"}
                    continue
                ref=entry["requested_image"]
                row={"requested_image":ref,"observed_image_id":entry["image_id"],
                     "observed_repo_digests":entry["repo_digests"],"status":"UNRESOLVED"}
                result["services"][key]=row
                if ref not in cache:
                    try:
                        cache[ref]=resolve(ref,fetch)
                    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as exc:
                        cache[ref]={"failure_class":type(exc).__name__}
                resolved=cache[ref]
                if "failure_class" in resolved:
                    row.update(resolved)
                    result["unresolved"]+=1
                    continue
                row["registry_chain"]=resolved
                result["registry_chain_verified"]+=1
                if matches(entry,resolved):
                    row["status"]="MATCH"
                    result["observation_matches"]+=1
                else:
                    row["status"]="OBSERVATION_MISMATCH"
                    result["observation_mismatches"]+=1
        require(len(result["services"])==33 and sum(result[k] for k in
                ("observation_matches","observation_mismatches","unresolved"))==32,"incomplete accounting")
        if result["unresolved"]==0 and time.monotonic()-started<=CAP:
            result["status"]="OBSERVATIONS_MATCH_REVIEW_REQUIRED" if result["observation_mismatches"]==0 else "OBSERVATION_MISMATCH"
    finally:
        result["elapsed_seconds"]=time.monotonic()-started
        if result["elapsed_seconds"]>CAP:
            result["status"]="INCOMPLETE"
        out=Path(out)
        out.parent.mkdir(parents=True,exist_ok=True)
        with os.fdopen(os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as f:
            json.dump(result,f,indent=2,allow_nan=False)
        print(json.dumps(result,indent=2,allow_nan=False))
    # Mismatches and unresolved requests are a failed verification, not a ranking.
    return 0 if result["status"]=="OBSERVATIONS_MATCH_REVIEW_REQUIRED" else 2


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",required=True)
    args=parser.parse_args()
    raise SystemExit(run(args.out))
