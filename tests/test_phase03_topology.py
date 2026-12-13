import copy
import json
import unittest

import phase03_topology as t
import sources


class SupabaseTopologyTests(unittest.TestCase):
    def setUp(self):
        e,_=t.load_expectation()
        pin=sources.load_lock()["platforms"]["supabase"]
        self.source={"platform":"supabase","commit":pin["commit"],"tree":pin["tree"],
                     "source_verified":True,"runtime_verified":False}
        self.subset=sorted(t.SUBSET)
        self.model={"services":{k:{"image":v,"environment":{"PASSWORD":"DO_NOT_EMIT"},
                                   "volumes":["/private/path:/data"]}
                                for k,v in e["services"].items()}}
        self.model["services"]["rest"]["depends_on"]={"db":{"condition":"service_healthy"}}
        self.model["services"]["studio"]["depends_on"]=["api-gw","meta"]

    def test_complete_declaration_is_not_runtime_admission(self):
        r=t.inspect_supabase(self.model,self.source,self.subset)
        self.assertEqual(r["status"],"SOURCE_INVENTORY_VERIFIED")
        self.assertEqual((r["declared_services"],r["diagnostic_services"]),(11,6))
        self.assertEqual(r["not_exercised_by_subset"],["api-gw","functions","meta","studio","supavisor"])
        for k in ("ranked_ready","gateway_runtime_verified","full_topology_runtime_verified","registry_digests_verified"):
            self.assertIs(r[k],False)
        self.assertNotIn("DO_NOT_EMIT",json.dumps(r))
        self.assertNotIn("/private/path",json.dumps(r))
        self.assertEqual(r["services"]["rest"]["depends_on"],["db"])

    def test_reject_drift_and_invalid_dependency_graph(self):
        for case in ("missing","extra","image","dependency","cycle","subset_dependency","profiles","build"):
            m=copy.deepcopy(self.model)
            services=m["services"]
            if case=="missing": del services["api-gw"]
            elif case=="extra": services["extra"]={"image":"test:1"}
            elif case=="image": services["api-gw"]["image"]="envoyproxy/envoy:latest"
            elif case=="dependency": services["studio"]["depends_on"]=["unknown"]
            elif case=="cycle":
                services["meta"]["depends_on"]=["studio"]
            elif case=="subset_dependency": services["rest"]["depends_on"]=["api-gw"]
            elif case=="profiles": services["studio"]["profiles"]=["disabled"]
            elif case=="build": services["studio"]["build"]={"context":"."}
            with self.subTest(case=case),self.assertRaises(ValueError):
                t.inspect_supabase(m,self.source,self.subset)

    def test_reject_wrong_source_or_subset(self):
        with self.assertRaises(ValueError):
            t.inspect_supabase(self.model,dict(self.source,tree="0"*40),self.subset)
        with self.assertRaises(ValueError):
            t.inspect_supabase(self.model,self.source,self.subset+["api-gw"])
