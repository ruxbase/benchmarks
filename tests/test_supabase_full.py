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
        self.model["services"]["supavisor"]["ulimits"]={"nofile":{"soft":100000,"hard":100000}}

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

    def test_pooler_failure_classification_is_allowlisted(self):
        log="** (Postgrex.Error) ERROR 28P01 (invalid_password) secret_password\n** (MatchError) no match of right hand side value: private_token"
        result=full.pooler_log_evidence(log)
        self.assertEqual(result["categories"],["DB_AUTH_FAILURE","MATCH_ERROR","POSTGREX_ERROR"])
        self.assertNotIn("secret_password",str(result))
        self.assertNotIn("private_token",str(result))
        self.assertEqual(full.pooler_log_evidence("arbitrary private URL")["categories"],[])

    def test_pooler_command_classification(self):
        expected=["/bin/sh","-c",full.POOLER_COMMAND]
        self.assertEqual(full.pooler_command_state(expected),"EXPECTED_RUNTIME_COMMAND")
        escaped=expected[:2]+[expected[2].replace("$(cat","$$(cat")]
        self.assertEqual(full.pooler_command_state(escaped),"UNEXPANDED_COMPOSE_ESCAPE")
        self.assertEqual(full.pooler_command_state(["/bin/sh","-c","private command"]),"UNEXPECTED_COMMAND")

    def test_pooler_db_probe_only_accepts_boolean_vector(self):
        self.assertEqual(full.pooler_db_flags("t|t|f|f|t|f"),{
            "supavisor_schema":True,"migration_table":True,"tenants_table":False,
            "users_table":False,"supabase_admin_role":True,"pgbouncer_role":False})
        for raw in ("t|f","t|t|f|f|t|secret","t|t|f|f|t|f\nprivate"):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                full.pooler_db_flags(raw)

    def test_failed_pooler_diagnostics_does_not_mask_startup_failure(self):
        from unittest.mock import patch
        import subprocess
        states={k:{"state":"running","health":"starting"} for k in topology.EXPECTED}
        states["supavisor"]={"state":"exited","exit_code":1}
        evidence={}
        failed=subprocess.CompletedProcess([],1,"","container supavisor exited")
        with patch.object(full.subprocess,"run",return_value=failed),patch.object(full,"collect_startup_state",return_value=states),patch.object(full,"collect_pooler_failure",return_value={"status":"CAPTURED"}) as capture:
            with self.assertRaises(ValueError):
                full.start_full(["docker","compose"],self.root,evidence)
            capture.assert_called_once()
        self.assertEqual(evidence["status"],"INCOMPLETE")
        self.assertEqual(evidence["pooler_failure"],{"status":"CAPTURED"})

    def test_compose_success_with_starting_health_does_not_pass(self):
        from unittest.mock import patch
        import subprocess
        states={k:{"state":"running","health":"healthy"} for k in topology.EXPECTED}
        states["supavisor"]["health"]="starting"
        evidence={}
        with patch.object(full.subprocess,"run",return_value=subprocess.CompletedProcess([],0,"","")),patch.object(full,"collect_startup_state",return_value=states):
            with self.assertRaises(ValueError):
                full.start_full(["docker","compose"],self.root,evidence)
        self.assertEqual(evidence["status"],"INCOMPLETE")

    def test_pooler_nofile_matches_image_requirement(self):
        self.assertIn("nofile: {soft: 100000, hard: 100000}",full.override_text())
        self.model["services"]["supavisor"]["ulimits"]={"nofile":{"soft":100000,"hard":100000}}
        full.validate_isolation(self.model,self.root)
        for bad in ({"soft":65536,"hard":65536},{"soft":100000,"hard":200000},100000):
            self.model["services"]["supavisor"]["ulimits"]["nofile"]=bad
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                full.validate_isolation(self.model,self.root)

    def test_pooler_nofile_log_categories(self):
        result=full.pooler_log_evidence("Setting RLIMIT_NOFILE to 100000\n/app/limits.sh: line 6: ulimit: open files: cannot modify limit: Operation not permitted")
        self.assertEqual(result["categories"],["NOFILE_LIMIT_APPLY_FAILED","NOFILE_LIMIT_REQUESTED"])
        self.assertNotIn("Operation not permitted",str(result))

    def test_pooler_logs_include_stderr_without_exposing_raw_text(self):
        from unittest.mock import patch
        import subprocess
        proc=subprocess.CompletedProcess([],0,"Setting RLIMIT_NOFILE to 100000\n","ulimit: open files: cannot modify limit: Operation not permitted private-value")
        with patch.object(full.subprocess,"run",return_value=proc):
            result=full.capture_pooler_logs(["docker","compose"],self.root)
        self.assertEqual(result["categories"],["NOFILE_LIMIT_APPLY_FAILED","NOFILE_LIMIT_REQUESTED"])
        self.assertNotIn("private-value",str(result))

    def test_effective_nofile_requires_exact_limit(self):
        self.assertEqual(full.parse_nofile("100000\n100000\n"),{"soft":100000,"hard":100000})
        for raw in ("65536\n65536","100000\nunlimited","100000\n200000","100000"):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                full.parse_nofile(raw)
