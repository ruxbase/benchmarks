#!/usr/bin/env python3
"""Read-only local Docker runtime inventory and exact service lock comparison."""
import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import deployment
import resources
import stage_resources
import sources
import registry_provenance

CAP=120
DIGEST=r"[A-Za-z0-9._:/-]+@sha256:[a-f0-9]{64}"
IMAGE=r"sha256:[a-f0-9]{64}"


def require(ok,message):
    if not ok:
        raise ValueError(message)


def cpu(entry):
    nano,quota,period=(entry[k] for k in ("nano_cpus","cpu_quota","cpu_period"))
    require(all(type(v) is int for v in (nano,quota,period)),"invalid CPU fields")
    require(nano>=0 and quota>=-1 and period>=0,"invalid CPU fields")
    limits=[]
    if nano>0:
        limits.append(Decimal(nano)/1000000000)
    if quota>0:
        require(period>0,"invalid CPU period")
        limits.append(Decimal(quota)/period)
    require(limits and len(set(limits))==1,"unbounded or conflicting CPU limits")
    return limits[0]


def normalize(ids,expected,cpu_budget,memory_budget):
    require(sorted(e["service"] for e in ids.values())==sorted(expected),"service inventory mismatch")
    result={}
    issues=[]
    total_cpu=Decimal(0)
    total_memory=0
    for cid,e in sorted(ids.items()):
        name=e["service"]
        require(bool(re.fullmatch(r"[a-f0-9]{64}",cid)) and e["running"] is True,"invalid running identity")
        require(bool(re.fullmatch(IMAGE,e["image_id"])),"invalid image identity")
        digests=e["repo_digests"]
        require(isinstance(digests,list) and all(isinstance(d,str) and re.fullmatch(DIGEST,d) for d in digests)
                and len(set(digests))==len(digests),"invalid repository digests")
        try:
            count=cpu(e)
            total_cpu+=count
        except ValueError:
            count=None
            issues.append(name+":CPU_LIMIT_UNRESOLVED")
        mem=e["memory_limit"]
        require(type(mem) is int and mem>=0,"invalid memory limit")
        if mem==0:
            issues.append(name+":MEMORY_LIMIT_UNRESOLVED")
        total_memory+=mem
        if not digests:
            issues.append(name+":NO_REPO_DIGEST_LOCAL_BUILD_PROVENANCE_REQUIRED")
        result[name]={"container_id":cid,"image_id":e["image_id"],"repo_digests":sorted(digests),
                      "cpu_limit":str(count.normalize()) if count is not None else None,"memory_bytes":mem}
    if total_cpu>cpu_budget or total_memory>memory_budget:
        issues.append("STACK_BUDGET_EXCEEDED")
    return result,issues,{"cpu_limit_sum":str(total_cpu.normalize()),"memory_limit_sum_bytes":total_memory,
                          "cpu_limits_complete":all(e["cpu_limit"] is not None for e in result.values()),
                          "memory_limits_complete":all(e["memory_bytes"]>0 for e in result.values())}


def lock_view(services):
    return {"schema":1,"services":{name:{k:e[k] for k in ("image_id","repo_digests","cpu_limit","memory_bytes")}
                                   for name,e in sorted(services.items())}}


def compare_lock(expected,actual):
    require(isinstance(expected,dict) and set(expected)=={"schema","services"} and
            type(expected["schema"]) is int and expected["schema"]==1 and isinstance(expected["services"],dict),
            "invalid lock schema")
    for name,e in expected["services"].items():
        require(isinstance(name,str) and re.fullmatch(r"[A-Za-z0-9_.-]+",name) and isinstance(e,dict) and
                set(e)=={"image_id","repo_digests","cpu_limit","memory_bytes"},"invalid lock service")
        require(isinstance(e["image_id"],str) and re.fullmatch(IMAGE,e["image_id"]),"invalid expected image")
        require(isinstance(e["repo_digests"],list) and bool(e["repo_digests"]) and
                all(isinstance(d,str) and re.fullmatch(DIGEST,d) for d in e["repo_digests"]) and
                e["repo_digests"]==sorted(set(e["repo_digests"])),"invalid expected digests")
        require(isinstance(e["cpu_limit"],str) and deployment.cpu_count(e["cpu_limit"])>0 and
                type(e["memory_bytes"]) is int and e["memory_bytes"]>0,"invalid expected limits")
    return expected==actual


def isolation(cid,deadline):
    # Docker template emits selected fields only; no env, arguments or mount paths.
    template='{"privileged":{{json .HostConfig.Privileged}},"network":{{json .HostConfig.NetworkMode}},"pid":{{json .HostConfig.PidMode}},"ipc":{{json .HostConfig.IpcMode}},"devices":{{json .HostConfig.Devices}},"device_requests":{{json .HostConfig.DeviceRequests}},"restart_count":{{json .RestartCount}},"started":{{json .State.StartedAt}},"mounts":{{json .Mounts}}}'
    # Avoid collecting mount paths and device details entirely: replace templates
    # with counts/booleans before invoking inspect.
    template=template.replace('{{json .HostConfig.Devices}}','{{len .HostConfig.Devices}}').replace('{{json .HostConfig.DeviceRequests}}','{{len .HostConfig.DeviceRequests}}').replace('{{json .Mounts}}','[{{range $i,$m := .Mounts}}{{if $i}},{{end}}{"type":{{json $m.Type}},"rw":{{json $m.RW}}}{{end}}]')
    row=json.loads(resources.docker(deadline,"inspect","--format",template,cid))
    require(type(row["restart_count"]) is int and row["restart_count"]>=0 and
            isinstance(row["started"],str) and re.fullmatch(r"\d{4}-\d\d-\d\dT[0-9:.]+Z",row["started"]),"invalid runtime generation")
    require(type(row["privileged"]) is bool and all(type(row[k]) is int and row[k]>=0 for k in ("devices","device_requests")),"invalid isolation fields")
    require(all(isinstance(row[k],str) for k in ("network","pid","ipc")),"invalid namespace fields")
    mount_types=[]
    for mount in row["mounts"]:
        require(mount["type"] in ("bind","volume","tmpfs","npipe","cluster","image") and type(mount["rw"]) is bool,"unknown mount type")
        mount_types.append({"type":mount["type"],"rw":mount["rw"]})
    # Only classify namespace modes, not names/paths.
    unsafe= row["privileged"] or bool(row["devices"] or row["device_requests"]) or any(row[k]=="host" or row[k].startswith("container:") for k in ("network","pid","ipc"))
    return {"namespace_or_device_review":bool(unsafe),"mounts":sorted(mount_types,key=lambda m:(m["type"],m["rw"])),
            "restart_count":row["restart_count"],"started_at":row["started"]}


def capture(project,services,origin,out,cpu_budget,memory_budget,expected_lock=None,confirmed=False):
    require(confirmed,"disposable confirmation required")
    stage_resources.validate_config(project,services,origin)
    cpu_budget=deployment.cpu_count(cpu_budget)
    memory_budget=deployment.memory_bytes(memory_budget)
    out=Path(out)
    out.mkdir(mode=0o700,exist_ok=False)
    started=time.monotonic()
    deadline=started+CAP
    result={"kind":"DOCKER_RUNTIME_INVENTORY","status":"INCOMPLETE","ranked_ready":False,
            "project":project,"expected_services":sorted(services),"cpu_budget":str(cpu_budget),
            "memory_budget_bytes":memory_budget,"cap_seconds":CAP,"issues":[],
            "host_exclusivity":"NOT_ESTABLISHED","topology_equivalence":"NOT_ESTABLISHED",
            "source_build_provenance":"NOT_ESTABLISHED","generator_admission":"NOT_ESTABLISHED"}
    try:
        ids=resources.identify(project,deadline)
        normalized,issues,totals=normalize(ids,services,cpu_budget,memory_budget)
        result.update(services=normalized,totals=totals)
        result["issues"]=issues
        stage_resources.port_binding(ids,origin,deadline)
        first={cid:isolation(cid,deadline) for cid in ids}
        for name,e in normalized.items():
            details=first[e["container_id"]]
            e["isolation"]=details
            if details["namespace_or_device_review"]:
                issues.append(name+":NAMESPACE_OR_DEVICE_REVIEW")
            if any(m["type"]!="volume" for m in details["mounts"]):
                issues.append(name+":NON_VOLUME_MOUNT_REVIEW")
        result["lock_candidate"]=lock_view(normalized)
        if expected_lock is None:
            result["lock_match"]="NOT_CHECKED"
            issues.append("INDEPENDENT_LOCK_REVIEW_REQUIRED")
        else:
            raw=Path(expected_lock).read_bytes()
            require(len(raw)<=1048576,"oversized expected lock")
            result["expected_lock_sha256"]=hashlib.sha256(raw).hexdigest()
            result["lock_match"]="MATCH" if compare_lock(json.loads(raw),result["lock_candidate"]) else "MISMATCH"
            if result["lock_match"]=="MISMATCH":
                issues.append("RUNTIME_LOCK_MISMATCH")
        # No unrelated container names/IDs in receipt.
        all_ids=resources.docker(deadline,"ps","--no-trunc","--format","{{.ID}}").splitlines()
        require(all(re.fullmatch(r"[a-f0-9]{64}",i) for i in all_ids) and set(ids)<=set(all_ids),"running host inventory changed")
        result["other_running_docker_containers"]=len(set(all_ids)-set(ids))
        if result["other_running_docker_containers"]:
            issues.append("OTHER_RUNNING_DOCKER_CONTAINERS")
        require(resources.identify(project,deadline)==ids and
                {cid:isolation(cid,deadline) for cid in ids}==first,"runtime identity changed")
        stage_resources.port_binding(ids,origin,deadline)
        result["stable_snapshot"]=True
        result["status"]="REVIEW_REQUIRED" if issues else "RUNTIME_LOCK_CHECK_PASS"
    except (ValueError,OSError,KeyError,TypeError,ArithmeticError,subprocess.SubprocessError) as exc:
        result["failure_class"]=type(exc).__name__
    finally:
        result["elapsed_seconds"]=time.monotonic()-started
        if result["elapsed_seconds"]>CAP:
            result["status"]="INCOMPLETE"
        with os.fdopen(os.open(out/"runtime.json",os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as fp:
            json.dump(result,fp,indent=2,allow_nan=False)
    return result


def canonical_pinned_reference(ref):
    """Docker RepoDigests contain repository@digest, never repository:tag@digest."""
    require(isinstance(ref,str) and re.fullmatch(DIGEST,ref),"invalid pinned reference")
    name,digest=ref.split("@",1)
    # A registry port is not a tag: only remove a colon in the final path segment.
    prefix,sep,leaf=name.rpartition("/")
    repository=prefix+sep+leaf.split(":",1)[0]
    require(bool(repository) and not repository.endswith("/"),"invalid pinned repository")
    return repository+"@"+digest


def admitted_pin(row):
    """Digest-pinned spelling of an admitted registry chain's own requested reference."""
    return row["requested_image"]+"@"+row["registry_chain"]["root_digest"]


def observe_ci(platform,project,origin,model,out,evidence):
    """Attach an observed (never approved) service lock to a real live CI receipt."""
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            "actual runtime observation requires fresh hosted CI")
    pin=sources.load_lock()["platforms"][platform]
    require(isinstance(model,dict) and bool(model),"declared service model required")
    refs={name:svc["image"] for name,svc in model.items()}
    require(all(isinstance(ref,str) and re.fullmatch(r"[A-Za-z0-9._:/-]+(?:@sha256:[a-f0-9]{64})?",ref)
                for ref in refs.values()),"invalid declared image reference")
    evidence.update(kind="LIVE_PLATFORM_RUNTIME_OBSERVATION",platform=platform,
                    status="INCOMPLETE",ranked_ready=False,source_commit=pin["commit"],
                    source_tree=pin["tree"],source_to_runtime_provenance="NOT_ESTABLISHED",
                    budget_profile="existing Ruxbase diagnostic budget only; not approved equal allocation",
                    requested_images=dict(sorted(refs.items())))
    snapshot=capture(project,sorted(refs),origin,out,"5","6g",confirmed=True)
    evidence["inventory"]=snapshot
    require(snapshot["status"]=="REVIEW_REQUIRED" and snapshot.get("stable_snapshot") is True,
            "runtime observation incomplete")
    deadline=time.monotonic()+30
    # Check the actual configured reference and the locally resolved image ID,
    # not merely the existence of a repo digest on the daemon.
    for name,ref in sorted(refs.items()):
        entry=snapshot["services"][name]
        actual=json.loads(resources.docker(deadline,"inspect","--format","{{json .Config.Image}}",entry["container_id"]))
        resolved=resources.docker(deadline,"image","inspect","--format","{{.Id}}",ref)
        require(actual==ref and resolved==entry["image_id"],"declared image reference differs from running image")
        if "@sha256:" in ref:
            require(canonical_pinned_reference(ref) in entry["repo_digests"],"requested digest not observed")
    ids=resources.identify(project,deadline)
    require(set(ids)=={e["container_id"] for e in snapshot["services"].values()},"runtime membership changed after capture")
    for name,entry in snapshot["services"].items():
        actual=ids[entry["container_id"]]
        require(actual["service"]==name and actual["image_id"]==entry["image_id"] and
                sorted(actual["repo_digests"])==entry["repo_digests"] and
                isolation(entry["container_id"],deadline)==entry["isolation"],
                "runtime generation changed after reference verification")
    if os.environ.get("BENCH_VERIFY_REGISTRY")=="true":
        chains=registry_provenance.load_chain_candidate()["services"]
        binding={}
        evidence["registry_runtime_binding"]=binding
        for name,ref in sorted(refs.items()):
            if model[name].get("build"):
                require(platform=="ruxbase" and name=="app","unexpected local build")
                binding[name]={"status":"LOCAL_BUILD_PROVENANCE_REQUIRED"}
                continue
            expected=chains[platform+"/"+name]
            require(ref in (expected["requested_image"],admitted_pin(expected)),"registry candidate requested reference differs")
            entry=snapshot["services"][name]
            row={"status":"INCOMPLETE"}
            binding[name]=row
            try:
                desc=json.loads(resources.docker(deadline,"inspect","--format","{{json .ImageManifestDescriptor}}",entry["container_id"]))
            except (ValueError,OSError,subprocess.SubprocessError):
                desc=None
            row["status"]=registry_provenance.runtime_binding(entry,expected["registry_chain"],desc)
            row["manifest_digest"]=desc["digest"] if desc else None
            row["registry_chain"]=expected["registry_chain"]
        require(resources.identify(project,deadline)==ids and all(isolation(e["container_id"],deadline)==e["isolation"]
                for e in snapshot["services"].values()),"runtime changed after registry binding")
        evidence["registry_binding_status"]="EXTERNAL_IDENTITIES_VERIFIED_REVIEW_REQUIRED"
    # A locally built image can have RepoDigests; that is not a registry or
    # source-to-image attestation. Keep provenance unresolved explicitly.
    import platform_envelope
    if platform_envelope.enabled():
        evidence["shared_envelope"]=platform_envelope.capture(platform,project)
    evidence["local_build_services"]=sorted(name for name,svc in model.items() if svc.get("build"))
    evidence["reference_identity_verified"]=True
    evidence["status"]="OBSERVED_REVIEW_REQUIRED"
    return evidence


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project",required=True)
    p.add_argument("--services",required=True)
    p.add_argument("--origin",required=True)
    p.add_argument("--out",required=True)
    p.add_argument("--cpu-budget",required=True)
    p.add_argument("--memory-budget",required=True)
    p.add_argument("--expected-lock")
    p.add_argument("--confirm-disposable",action="store_true")
    a=p.parse_args()
    try:
        result=capture(a.project,a.services.split(","),a.origin,a.out,a.cpu_budget,a.memory_budget,a.expected_lock,a.confirm_disposable)
        print(json.dumps(result,indent=2,allow_nan=False))
        return {"RUNTIME_LOCK_CHECK_PASS":0,"REVIEW_REQUIRED":1}.get(result["status"],2)
    except (ValueError,OSError,KeyError,TypeError,ArithmeticError,subprocess.SubprocessError):
        print("Runtime inventory unavailable; no admission claim.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
