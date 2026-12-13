import copy
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import runtime_inventory as r


class RuntimeTests(unittest.TestCase):
    def entries(self):
        return {"a"*64:{"service":"api","running":True,"image_id":"sha256:"+"b"*64,
                        "repo_digests":["python@sha256:"+"c"*64],"nano_cpus":1000000000,
                        "cpu_quota":0,"cpu_period":0,"memory_limit":536870912}}

    def test_limits_and_lock(self):
        ids=self.entries()
        rows,issues,total=r.normalize(ids,["api"],Decimal(1),536870912)
        self.assertEqual(issues,[])
        self.assertEqual(total["cpu_limit_sum"],"1")
        lock=r.lock_view(rows)
        self.assertTrue(r.compare_lock(lock,lock))
        mismatch=copy.deepcopy(lock)
        mismatch["services"]["api"]["image_id"]="sha256:"+"d"*64
        self.assertFalse(r.compare_lock(mismatch,lock))
        for key,value in (("nano_cpus",0),("memory_limit",0),("repo_digests",[]),("cpu_quota",200000)):
            changed=self.entries()
            changed["a"*64][key]=value
            self.assertTrue(r.normalize(changed,["api"],Decimal(1),536870912)[1])
        self.assertTrue(r.normalize(ids,["api"],Decimal(".5"),536870912)[1])
        with self.assertRaises(ValueError):
            r.normalize(ids,["api","db"],Decimal(1),536870912)

    def test_capture_and_generation_change(self):
        ids=self.entries()
        iso={"namespace_or_device_review":False,"mounts":[],"restart_count":0,"started_at":"2026-12-13T00:00:00Z"}
        rows,_,_=r.normalize(ids,["api"],Decimal(1),536870912)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            lock=root/"lock.json"
            lock.write_text(json.dumps(r.lock_view(rows)))
            for change in (False,True):
                with patch.object(r.resources,"identify",return_value=ids),patch.object(r.stage_resources,"port_binding"),patch.object(r.resources,"docker",return_value="a"*64),patch.object(r,"isolation",side_effect=[iso,dict(iso,restart_count=int(change))]):
                    result=r.capture("rbbench-test",["api"],"http://127.0.0.1:18080",root/str(change),"1","512m",lock,True)
                self.assertEqual(result["status"],"INCOMPLETE" if change else "RUNTIME_LOCK_CHECK_PASS")
                self.assertFalse(result["ranked_ready"])
                self.assertEqual(result["host_exclusivity"],"NOT_ESTABLISHED")

    def test_live_observation_checks_reference_and_never_admits(self):
        ids=self.entries()
        rows,_,_=r.normalize(ids,["api"],Decimal(1),536870912)
        iso={"namespace_or_device_review":False,"mounts":[],"restart_count":0,"started_at":"2026-12-13T00:00:00Z"}
        rows["api"]["isolation"]=iso
        snapshot={"status":"REVIEW_REQUIRED","stable_snapshot":True,"services":rows}
        for mismatch in (False,True):
            result={}
            with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(r,"capture",return_value=snapshot),patch.object(r.resources,"identify",return_value=ids),patch.object(r,"isolation",return_value=iso),patch.object(r.resources,"docker",side_effect=[json.dumps("python:3.12" if not mismatch else "different:tag"),"sha256:"+"b"*64]):
                args=("ruxbase","rbbench-test","http://127.0.0.1:18080",{"api":{"image":"python:3.12"}},"unused",result)
                if mismatch:
                    with self.assertRaises(ValueError):
                        r.observe_ci(*args)
                    self.assertEqual(result["status"],"INCOMPLETE")
                else:
                    r.observe_ci(*args)
                    self.assertEqual(result["status"],"OBSERVED_REVIEW_REQUIRED")
                    self.assertTrue(result["reference_identity_verified"])
                self.assertFalse(result["ranked_ready"])

    def test_pinned_repository_digest_normalization_and_exact_binding(self):
        digest="sha256:"+"c"*64
        for ref,expected in (
            ("pgvector/pgvector:0.8.7-pg18-trixie@"+digest,"pgvector/pgvector@"+digest),
            ("localhost:5000/team/image:tag@"+digest,"localhost:5000/team/image@"+digest),
            ("localhost:5000/team/image@"+digest,"localhost:5000/team/image@"+digest)):
            self.assertEqual(r.canonical_pinned_reference(ref),expected)
        ids=self.entries()
        pinned="python:3.12@"+digest
        iso={"namespace_or_device_review":False,"mounts":[],"restart_count":0,"started_at":"2026-12-13T00:00:00Z"}
        for observed in ("python@"+digest,"different@"+digest,"python@sha256:"+"d"*64):
            current=copy.deepcopy(ids)
            current["a"*64]["repo_digests"]=[observed]
            rows,_,_=r.normalize(current,["api"],Decimal(1),536870912)
            rows["api"]["isolation"]=iso
            snapshot={"status":"REVIEW_REQUIRED","stable_snapshot":True,"services":rows}
            result={}
            with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(r,"capture",return_value=snapshot),patch.object(r.resources,"identify",return_value=current),patch.object(r,"isolation",return_value=iso),patch.object(r.resources,"docker",side_effect=[json.dumps(pinned),"sha256:"+"b"*64]):
                args=("ruxbase","rbbench-test","http://127.0.0.1:18080",{"api":{"image":pinned,"build":{"context":"."}}},"unused",result)
                if observed=="python@"+digest:
                    r.observe_ci(*args)
                    self.assertEqual(result["status"],"OBSERVED_REVIEW_REQUIRED")
                    self.assertEqual(result["local_build_services"],["api"])
                else:
                    with self.assertRaises(ValueError):
                        r.observe_ci(*args)
                    self.assertEqual(result["status"],"INCOMPLETE")

    def test_unresolved_resources_are_not_zero_allocations(self):
        ids=self.entries()
        ids["a"*64]["nano_cpus"]=0
        ids["a"*64]["memory_limit"]=0
        _,issues,total=r.normalize(ids,["api"],Decimal(5),6442450944)
        self.assertFalse(total["cpu_limits_complete"])
        self.assertFalse(total["memory_limits_complete"])
        self.assertIn("api:CPU_LIMIT_UNRESOLVED",issues)
        self.assertIn("api:MEMORY_LIMIT_UNRESOLVED",issues)

    def test_no_lock_never_passes(self):
        ids=self.entries()
        iso={"namespace_or_device_review":False,"mounts":[],"restart_count":0,"started_at":"2026-12-13T00:00:00Z"}
        with tempfile.TemporaryDirectory() as tmp,patch.object(r.resources,"identify",return_value=ids),patch.object(r.stage_resources,"port_binding"),patch.object(r.resources,"docker",return_value="a"*64),patch.object(r,"isolation",return_value=iso):
            result=r.capture("rbbench-test",["api"],"http://127.0.0.1:18080",Path(tmp)/"out","1","512m",confirmed=True)
        self.assertEqual(result["status"],"REVIEW_REQUIRED")
        self.assertEqual(result["lock_match"],"NOT_CHECKED")
