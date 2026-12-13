import copy
from pathlib import Path
import unittest
import live_supabase_full as full
import phase03_topology as topology


class FullSupabaseTests(unittest.TestCase):
    def setUp(self):
        self.root=Path("/tmp/rbbench-upstream")
        self.model={"services":{k:{"restart":"no"} for k in topology.EXPECTED}}
        self.model["services"]["api-gw"]["ports"]=[{"host_ip":"127.0.0.1","published":str(full.PORT),
                                                    "target":8000,"protocol":"tcp"}]
        self.model["services"]["db"]["volumes"]=[{"type":"bind","source":str(self.root/"data")}]

    def test_gateway_only_and_all_services(self):
        full.validate_isolation(self.model,self.root)
        text=full.override_text()
        self.assertEqual(text.count("!reset []"),10)
        self.assertEqual(text.count("!override"),1)
        self.assertIn("127.0.0.1:"+str(full.PORT)+":8000/tcp",text)

    def test_reject_unsafe_or_partial_model(self):
        for case in ("missing","backend_port","wildcard","privileged","host","mount","external","restart"):
            m=copy.deepcopy(self.model)
            db=m["services"]["db"]
            if case=="missing": del m["services"]["studio"]
            elif case=="backend_port": db["ports"]=[{"target":5432}]
            elif case=="wildcard": m["services"]["api-gw"]["ports"][0]["host_ip"]="0.0.0.0"
            elif case=="privileged": db["privileged"]=True
            elif case=="host": db["network_mode"]="host"
            elif case=="mount": db["volumes"][0]["source"]="/etc"
            elif case=="external": m["volumes"]={"old":{"external":True}}
            elif case=="restart": db["restart"]="always"
            with self.subTest(case=case),self.assertRaises(ValueError):
                full.validate_isolation(m,self.root)

    def test_startup_categories_never_emit_raw_daemon_text(self):
        raw="Error response from daemon: manifest unknown for secret-registry.invalid/token; no space left on device"
        result=full.startup_categories(raw)
        self.assertEqual(result,["DISK_EXHAUSTION","IMAGE_PULL_OR_MANIFEST"])
        self.assertNotIn("secret",str(result))
        self.assertEqual(full.startup_categories("unrecognized error with secret"),[])

    def test_failed_startup_retains_service_state_and_never_passes(self):
        from unittest.mock import patch
        import subprocess
        evidence={}
        states={k:{"state":"NOT_CREATED"} for k in topology.EXPECTED}
        states["db"]={"state":"exited","exit_code":1,"oom_killed":False}
        failed=subprocess.CompletedProcess([],1,"","dependency failed to start: container db is unhealthy")
        with patch.object(full.subprocess,"run",return_value=failed),patch.object(full,"collect_startup_state",return_value=states):
            with self.assertRaises(ValueError):
                full.start_full(["docker","compose"],self.root,evidence)
        self.assertEqual(evidence["status"],"INCOMPLETE")
        self.assertEqual(evidence["return_code"],1)
        self.assertEqual(evidence["categories"],["CONTAINER_UNHEALTHY"])
        self.assertEqual(evidence["services"]["db"]["exit_code"],1)
        self.assertEqual(evidence["state_capture"],"CAPTURED")

    def test_compose_success_without_complete_running_membership_is_rejected(self):
        from unittest.mock import patch
        import subprocess
        states={k:{"state":"running","health":"healthy"} for k in topology.EXPECTED}
        states["api-gw"]={"state":"NOT_CREATED"}
        evidence={}
        with patch.object(full.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"","")),patch.object(full,"collect_startup_state",return_value=states):
            with self.assertRaises(ValueError):
                full.start_full(["docker","compose"],self.root,evidence)
        self.assertEqual(evidence["services"]["api-gw"]["state"],"NOT_CREATED")
