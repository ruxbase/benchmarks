import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import dataset
import live_timed as l
import read_bench as r


class LiveTimedTests(unittest.TestCase):
    def test_direct_rest_isolated_to_ci_read_query(self):
        manifest={"profile":"small","post_count":200,"seed":42}
        for mode in ("read","query"):
            plan=r.extend_plan(r.plan("supabase","http://127.0.0.1:18300",manifest,0,10,10),mode)
            with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
                r.direct_rest_plan(plan)
            self.assertEqual(plan["topology"],"direct_rest")
            self.assertTrue(all(x["path"].startswith("/bench_posts?") for x in [*plan["records"],plan["foreign"],*plan.get("queries",[])]))
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"false"}):
            with self.assertRaises(ValueError):
                r.direct_rest_plan(r.extend_plan(r.plan("supabase","http://127.0.0.1:18300",manifest,0,10,10),"read"))

    def test_fail_stop_preserves_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(dataset,"load_profiles",return_value={"dataset_rows":{"small":200}}):
                manifest=dataset.generate(root/"fixture")
            evidence={}
            with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(r,"run",side_effect=ValueError("synthetic-secret")):
                with self.assertRaises(ValueError):
                    l.run("ruxbase","http://127.0.0.1:18090",root/"fixture",manifest,"ordinary",root/"out",evidence)
            self.assertEqual(evidence["status"],"INCOMPLETE")
            self.assertEqual([x["status"] for x in evidence["trials"]],["INCOMPLETE","NOT_RUN"])
            self.assertNotIn("synthetic-secret",(root/"out/live-timed.json").read_text())
