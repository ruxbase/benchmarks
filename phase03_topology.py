"""Phase 03A: verify pinned default Supabase Compose declaration before subset selection.

Only a source/config inventory. Never starts containers, emits credentials, approves
runtime images, or changes the diagnostic topology.
"""
import hashlib
import json
from pathlib import Path
import re

import sources
from bench import ROOT

PLAN=ROOT/"configs/supabase-topology.json"
SUBSET={"auth","db","imgproxy","realtime","rest","storage"}
EXPECTED={"studio","api-gw","auth","rest","realtime","storage","imgproxy","meta","functions","db","supavisor"}


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def load_expectation():
    raw=PLAN.read_bytes()
    e=json.loads(raw)
    pin=sources.load_lock()["platforms"]["supabase"]
    require(e["schema"]==1 and e["status"]=="SOURCE_EXPECTATION_ONLY" and e["ranked_ready"] is False
            and (e["source_commit"],e["source_tree"])==(pin["commit"],pin["tree"])
            and e["source_path"]=="docker/docker-compose.yml","topology expectation identity mismatch")
    require(set(e["services"])==EXPECTED and set(e["diagnostic_subset"])==SUBSET
            and e["gateway"]=="api-gw","topology expectation inventory mismatch")
    require(all(isinstance(v,str) and re.fullmatch(r"[A-Za-z0-9._/-]+:[A-Za-z0-9._-]+",v)
                for v in e["services"].values()),"invalid source image reference")
    return e,hashlib.sha256(raw).hexdigest()


def inspect_supabase(model,source_receipt,subset):
    expected,expectation_hash=load_expectation()
    require(source_receipt.get("platform")=="supabase" and source_receipt.get("source_verified") is True
            and source_receipt.get("runtime_verified") is False and
            (source_receipt.get("commit"),source_receipt.get("tree"))==
            (expected["source_commit"],expected["source_tree"]),"unverified pinned source")
    require(len(subset)==len(SUBSET) and set(subset)==SUBSET,"diagnostic subset changed")
    services=model["services"]
    require(isinstance(services,dict) and set(services)==EXPECTED,"official default service set mismatch")
    result={}
    for name,svc in sorted(services.items()):
        require(isinstance(svc,dict) and svc.get("image")==expected["services"][name],
                "official service image reference mismatch")
        require(not svc.get("profiles") and not svc.get("build"),"unexpected conditional or build service")
        deps=svc.get("depends_on",{})
        require(isinstance(deps,(dict,list)) and all(isinstance(k,str) for k in deps),
                "invalid declared dependency")
        require(len(set(deps))==len(deps) and set(deps)<=EXPECTED and name not in deps,
                "undeclared or self dependency")
        if name in SUBSET:
            require(set(deps)<=SUBSET,"diagnostic subset omits declared dependency")
        result[name]={"image_reference":svc["image"],"depends_on":sorted(deps),
                      "in_diagnostic_subset":name in SUBSET}
    # Detect dependency cycles instead of declaring a malformed model reviewed.
    visited=set()
    visiting=set()
    def visit(name):
        require(name not in visiting,"cyclic service dependency")
        if name in visited:
            return
        visiting.add(name)
        for dep in result[name]["depends_on"]:
            visit(dep)
        visiting.remove(name)
        visited.add(name)
    for name in result:
        visit(name)
    normalized=json.dumps(result,sort_keys=True,separators=(",",":")).encode()
    return {"kind":"SUPABASE_DEFAULT_TOPOLOGY_SOURCE_INVENTORY","status":"SOURCE_INVENTORY_VERIFIED",
            "ranked_ready":False,"source_commit":expected["source_commit"],"source_tree":expected["source_tree"],
            "expectation_sha256":expectation_hash,"inventory_sha256":hashlib.sha256(normalized).hexdigest(),
            "declared_services":len(result),"diagnostic_services":len(SUBSET),
            "not_exercised_by_subset":sorted(EXPECTED-SUBSET),
            "gateway":"api-gw","gateway_runtime_verified":False,"full_topology_runtime_verified":False,
            "registry_digests_verified":False,"optional_overlays":"NOT_REVIEWED",
            "services":result}
