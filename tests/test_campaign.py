import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import campaign as c


class CampaignTests(unittest.TestCase):
    def test_bounded_and_explicit_unsupported(self):
        p=c.stages("ruxbase",True,True)
        self.assertLessEqual(sum(s["budget_seconds"] for s in p),c.CAP)
        self.assertEqual([s["state"] for s in p],["PLANNED"]*4)
        p=c.stages("trailbase",True,True)
        self.assertEqual([s["state"] for s in p],["PLANNED"]*4)
        p=c.stages("appwrite",True,True)
        self.assertEqual([s["state"] for s in p],["PLANNED","PLANNED","UNSUPPORTED","PLANNED"])
        self.assertEqual(c.stages("supabase",False,False)[2]["state"],"NOT_REQUESTED")

    def test_failure_retained_and_later_stages_not_run(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.object(c,"child",return_value=("TIMEOUT",None)) as child:
                r=c.run("ruxbase","http://127.0.0.1:8090",root,root/"out",mutations=True,auth=True,confirmed=True)
                self.assertEqual(child.call_count,1)
            self.assertEqual(r["status"],"FAIL")
            self.assertEqual([s["state"] for s in r["stages"]],["TIMEOUT","NOT_RUN","NOT_RUN","NOT_RUN"])
            self.assertEqual(json.loads((root/"out"/"campaign.json").read_text())["status"],"FAIL")

    def test_no_false_pass_missing_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with patch.object(c,"child",return_value=("COMPLETED",0)):
                r=c.run("ruxbase","http://127.0.0.1:8090",root,root/"out",confirmed=True)
            self.assertEqual(r["stages"][0]["state"],"INVALID_EVIDENCE")
            self.assertEqual(r["status"],"FAIL")

    def test_confirmation_before_child(self):
        with patch.object(c,"child") as child:
            with self.assertRaises(ValueError):
                c.run("ruxbase","http://127.0.0.1:8090","missing","missing")
            child.assert_not_called()


if __name__=="__main__":
    unittest.main()
