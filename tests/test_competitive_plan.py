import unittest
from unittest.mock import patch
import competitive_plan as p

class CompetitivePlanTests(unittest.TestCase):
    def test_full_matrix_budget_and_no_rank(self):
        plan=p.compile_plan()
        self.assertEqual(plan["workload_seconds"],5280)
        self.assertEqual(plan["overhead_seconds"],1920)
        self.assertEqual(plan["cap_seconds"],7200)
        self.assertEqual(len(plan["stages"]),32)
        self.assertFalse(plan["ranked_ready"])
        self.assertEqual(plan["status"],"PLAN_ONLY_HOLD")
        self.assertEqual([x["platform"] for x in plan["stages"][::8]],list(p.PLATFORMS))
        for platform in p.PLATFORMS:
            rows=[s for s in plan["stages"] if s["platform"]==platform]
            self.assertEqual(sum(s["budget_seconds"] for s in rows),1320)
            self.assertEqual([s["scenario"] for s in rows],list(p.SCENARIOS))
            self.assertTrue(all(s["state"]=="NOT_RUN" for s in rows if s["disposition"]!="NOT_EQUIVALENT"))

    def test_exclusions_and_distinct_cohorts(self):
        rows={(r["platform"],r["scenario"]):r for r in p.compile_plan()["stages"]}
        for s in ("B01","B02","B05"):
            self.assertEqual(rows["appwrite",s]["disposition"],"NOT_EQUIVALENT")
        self.assertNotEqual(rows["trailbase","B02"]["cohort"],rows["ruxbase","B02"]["cohort"])
        self.assertNotEqual(rows["appwrite","B08"]["cohort"],rows["supabase","B08"]["cohort"])
        self.assertEqual(rows["ruxbase","B01"]["disposition"],"BLOCKED_TIMED_CRUD")
        self.assertEqual(rows["ruxbase","B06"]["budget_seconds"],0)

    def test_order_must_include_all_four(self):
        order=list(reversed(p.PLATFORMS))
        self.assertEqual(p.compile_plan(order)["platform_order"],order)
        for bad in ([p.PLATFORMS[0]],list(p.PLATFORMS)+["postgresql"],["ruxbase"]*4):
            with self.assertRaises(ValueError): p.compile_plan(bad)

    def test_budget_drift_refused(self):
        import bench
        real=bench.plan("competitive")
        for change in (dict(real,cap_seconds=9000),dict(real,total_seconds=6000),
                       dict(real,budgets=dict(real["budgets"],auth=121))):
            with patch.object(bench,"plan",return_value=change),self.assertRaises(ValueError):
                p.compile_plan()
