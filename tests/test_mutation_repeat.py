import unittest
from unittest.mock import patch
import dataset
import mutation_repeat as m


class RepeatTests(unittest.TestCase):
    def test_repeated_lifecycle_and_fail_stop(self):
        for fail in (False,True):
            with self.subTest(fail=fail):
                evidence={}
                def run(platform,origin,tokens,scan,cycle,**kwargs):
                    if fail and cycle["round"]==2:
                        raise ValueError("simulated failure")
                    cycle.update(status="DIAGNOSTIC_PASS",cleanup="PASS",created=1,read_verified=2,deleted=1,
                                 create_denied=4,read_denied=2,delete_denied=3,synthetic_record_id=str(cycle["round"]))
                with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(m.crud_records,"run",side_effect=run):
                    args=("ruxbase","http://127.0.0.1:18090",["owner","peer","foreign"],lambda:[],evidence)
                    if fail:
                        with self.assertRaises(ValueError):
                            m.repeat_crud(*args)
                        self.assertEqual([x["status"] for x in evidence["rounds"]],
                                         ["DIAGNOSTIC_PASS","INCOMPLETE","NOT_RUN","NOT_RUN"])
                    else:
                        self.assertEqual(m.repeat_crud(*args)["completed_rounds"],4)
                        self.assertEqual(evidence["status"],"DIAGNOSTIC_PASS")
                self.assertFalse(evidence["ranked_ready"])

    def test_serial_mixed_restores_and_preserves_failure(self):
        manifest={"post_count":200,"seed":42}
        original={x["id"]:x for x in dataset.rows("posts",200,42)}
        for fail in (False,True):
            with self.subTest(fail=fail):
                rows={k:dict(v) for k,v in original.items()}
                evidence={}
                def request(origin,method,path,headers,body=None):
                    row=rows[path.split("/")[-1]]
                    actor=headers.get("Authorization")
                    allowed=actor in ("owner","peer") and row["tenant_id"]=="t00000000000000" or actor=="foreign" and row["tenant_id"]=="t00000000000001"
                    if not allowed:
                        return 404,None,1
                    if method=="PATCH":
                        self.assertEqual(actor,"owner")
                        row.update(body)
                        if fail and "serial mixed update" in body["title"]:
                            return 500,None,1
                    return 200,dict(row),1
                with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}),patch.object(m.auth_probe,"request",side_effect=request):
                    args=("ruxbase","http://127.0.0.1:18090",manifest,["owner","peer","foreign"],evidence)
                    if fail:
                        with self.assertRaises(ValueError):
                            m.mixed(*args)
                        self.assertEqual(evidence["status"],"INCOMPLETE")
                        self.assertTrue(evidence["rounds"][0]["restored"])
                        self.assertEqual(evidence["rounds"][1]["status"],"NOT_RUN")
                    else:
                        self.assertEqual(m.mixed(*args)["status"],"DIAGNOSTIC_PASS")
                        self.assertEqual((evidence["measured_reads"],evidence["measured_updates"]),(16,4))
                self.assertEqual(rows,original)
                self.assertFalse(evidence["ranked_ready"])
