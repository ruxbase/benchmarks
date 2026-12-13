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
