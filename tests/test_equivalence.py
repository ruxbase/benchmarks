import copy
import unittest
from unittest.mock import patch

import equivalence as e


class EquivalenceTests(unittest.TestCase):
    def test_exact_matrix_and_no_ranked_cells(self):
        report=e.assess(e.load_contract(),self.report())
        self.assertEqual(len(report["cells"]),32)
        self.assertEqual(report["status"],"EQUIVALENCE_GAPS_OPEN")
        self.assertFalse(report["ranked_ready"])
        self.assertEqual(report["competitive_execution"],"NOT_RUN")
        self.assertEqual(report["eligible_ranked_cells"],0)

    def report(self):
        entries=[]
        for platform in e.PLATFORMS:
            scenarios={b:{"state":"DIAGNOSTIC_PASS"} for b in e.SCENARIOS}
            scenarios["B06"]={"state":"NOT_MEASURED_NATIVE_STACK"}
            scenarios["B05"]["producer"]="ordinary_owner"
            if platform=="appwrite":
                for b in ("B01","B02"):
                    scenarios[b]["state"]="NOT_EQUIVALENT"
                scenarios["B05"]["producer"]="scoped_setup_key_diagnostic_only"
                scenarios["B07"]["state"]="OBSERVED_AVAILABILITY_FAILURE"
            entries.append({"platform":platform,"admission":"ACCEPTED","ranked_ready":False,
                            "scenarios":scenarios,"envelope_sha256":"a"*64,
                            "identity":{"revision":"b"*40,"run_id":"123","run_attempt":"1"},
                            "job_status":"success",
                            "input_sha256":dict.fromkeys(e.phase02.KEYS[platform],"c"*64)})
        entries.append({"platform":"resources","admission":"ACCEPTED","ranked_ready":False,
                        "scenarios":{"B06":{"state":"ENGINE_DIAGNOSTIC_ONLY"}},
                        "envelope_sha256":"a"*64,"identity":{"revision":"b"*40,"run_id":"123","run_attempt":"1"},
                        "job_status":"success","input_sha256":{"live":"c"*64}})
        return {"schema":1,"kind":"UNIFIED_PHASE02_DIAGNOSTIC_REPORT","ranked_ready":False,
                "status":"DIAGNOSTIC_EVIDENCE_COMPLETE","competitive_execution":"NOT_RUN",
                "phase02_owner_review":"REQUIRED","identity":{"revision":"b"*40,"run_id":"123","run_attempt":"1"},
                "entries":entries}

    def test_known_non_equivalence_and_resource_gap(self):
        report=e.assess(e.load_contract(),self.report())
        cells={(c["platform"],c["scenario"]):c for c in report["cells"]}
        for scenario in ("B01","B02","B05"):
            self.assertEqual(cells["appwrite",scenario]["disposition"],"NOT_EQUIVALENT")
        self.assertIn("MUTATION_RESPONSE_MISMATCH",cells["trailbase","B02"]["blockers"])
        for platform in e.PLATFORMS:
            self.assertEqual(cells[platform,"B06"]["disposition"],"NOT_MEASURED")
            self.assertFalse(cells[platform,"B07"]["ranked_eligible"])
        self.assertEqual(cells["appwrite","B07"]["observed_state"],"OBSERVED_AVAILABILITY_FAILURE")

    def test_reject_incomplete_or_mixed_run_report(self):
        for mutation in (
            lambda r:r.update(ranked_ready=True),
            lambda r:r.update(status="INCOMPLETE"),
            lambda r:r["entries"][0].update(admission="PARTIAL"),
            lambda r:r["entries"][0]["identity"].update(run_attempt="2"),
            lambda r:r["entries"][0]["scenarios"].pop("B01"),
            lambda r:r["entries"][2]["scenarios"]["B02"].update(state="DIAGNOSTIC_PASS"),
            lambda r:r["entries"][2]["scenarios"]["B05"].update(producer="ordinary_owner"),
            lambda r:r["entries"].append(r["entries"][0])):
            row=self.report()
            mutation(row)
            with self.assertRaises(ValueError): e.assess(e.load_contract(),row)

    def test_contract_cannot_remove_known_blocker_or_enable_ranking(self):
        for mutation in (
            lambda c:c.update(ranked_ready=True),
            lambda c:c["platform_blockers"]["appwrite"].pop("B01"),
            lambda c:c["common_blockers"]["B06"].clear(),
            lambda c:c["platform_blockers"]["trailbase"]["B02"].clear(),
            lambda c:c["common_blockers"].pop("B08")):
            c=e.load_contract()
            mutation(c)
            with self.assertRaises(ValueError): e.validate_contract(c)

    def test_diagnostic_evidence_does_not_override_newer_failed_attempt(self):
        result=e.assess(e.load_contract(),self.report())
        self.assertEqual(result["historical_appwrite_b07"]["attempt_1"]["state"],"INVALID_EVIDENCE")
        self.assertEqual(result["historical_appwrite_b07"]["attempt_2"]["state"],"OBSERVED_AVAILABILITY_FAILURE")
        self.assertFalse(result["historical_appwrite_b07"]["ranked_eligible"])
