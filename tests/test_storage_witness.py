import copy
import unittest
from unittest.mock import patch
import storage_witness as w
import remote_storage
import storage_repeat

class StorageWitnessTests(unittest.TestCase):
    def inputs(self):
        trial="a"*32
        owner=remote_storage.identifier(trial,"owner")
        negatives=[remote_storage.identifier(trial,s) for s in ("foreign","anonymous")]
        binding={"trial_id":trial,"source_commit":"1"*40,"source_tree":"2"*40,
                 "host_receipt_sha256":{"sut":"3"*64,"generator":"4"*64},
                 "link_receipt_sha256":{"target":"5"*64,"generator":"6"*64}}
        receipt={"kind":"PRIVATE_REMOTE_FEATURE_DIAGNOSTIC","mode":"storage-lifecycle","platform":"appwrite",
                 "status":"API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED","ranked_ready":False,
                 "private_route_rechecked":True,"remote_transport":binding,
                 "feature_window":{"kind":"remote_feature_workflow_window","start_unix_ms":10000,"end_unix_ms":20000},
                 "storage":{"status":"API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED","trial_object_id":owner,
                            "live_checkpoint_start_unix_ms":14000,"live_checkpoint_end_unix_ms":16000,
                            "negative_object_ids":negatives,"denied_uploads":2,"denied_deletes":2,"denied_downloads":2,
                            "uploaded":1,"deleted":1,"download_verified":True,"file_bytes":65536,
                            "file_sha256":storage_repeat.DIGEST,"independent_sut_verification":"REQUIRED"}}
        snapshots=[]
        for phase,stamp in (("before",9000),("live",15000),("after",21000)):
            rows=[] if phase!="live" else [{"id":owner,"bytes":65536,"sha256":storage_repeat.DIGEST,
                                             "owner":"u00000000000000","tenant":"t00000000000000",
                                             "acl":['read("user:u00000000000000")','delete("user:u00000000000000")']}]
            snapshots.append({"phase":phase,"observed_unix_ms":stamp,"objects":rows,
                              "physical_objects":0 if phase!="live" else 1,
                              "native_export_sha256":"7"*64})
        witness={"kind":"SUT_STORAGE_OPERATOR_EXPORT","platform":"appwrite","ranked_ready":False,
                 "binding":binding,"snapshots":snapshots,"provenance":"OPERATOR_EXPORT_NOT_AUTHENTICATED"}
        return receipt,witness

    def test_review_required_not_admission(self):
        r,s=self.inputs()
        result=w.reconcile(r,s,0,100)
        self.assertEqual(result["status"],"CONTENT_MATCH_REVIEW_REQUIRED")
        self.assertFalse(result["ranked_ready"])
        self.assertEqual(result["competitive_admission"],"HOLD")

    def test_reject_wrong_binding_leak_extra_or_unbracketed(self):
        r,s=self.inputs()
        for field in ("binding","extra","cleanup","clock","digest","acl"):
            bad=copy.deepcopy(s)
            if field=="binding": bad["binding"]["trial_id"]="b"*32
            elif field=="extra": bad["snapshots"][1]["objects"].append(copy.deepcopy(bad["snapshots"][1]["objects"][0]))
            elif field=="cleanup": bad["snapshots"][2]["physical_objects"]=1
            elif field=="clock": bad["snapshots"][0]["observed_unix_ms"]=10000
            elif field=="digest": bad["snapshots"][1]["objects"][0]["sha256"]="0"*64
            elif field=="acl": bad["snapshots"][1]["objects"][0]["acl"]=[]
            with self.subTest(field=field),self.assertRaises(ValueError): w.reconcile(r,bad,0,100)

    def test_reject_incomplete_api_or_missing_negative(self):
        r,s=self.inputs()
        for field in ("status","negative_object_ids","denied_deletes"):
            bad=copy.deepcopy(r)
            if field=="status": bad["status"]="INCOMPLETE"
            elif field=="negative_object_ids": bad["storage"][field]=[]
            else: bad["storage"][field]=1
            with self.assertRaises(ValueError): w.reconcile(bad,s,0,100)

    def test_live_snapshot_must_be_inside_confirmed_present_interval(self):
        r,s=self.inputs()
        for timestamp in (13999,14000,16000,16001):
            bad=copy.deepcopy(s)
            bad["snapshots"][1]["observed_unix_ms"]=timestamp
            with self.assertRaises(ValueError): w.reconcile(r,bad,0,100)
        bad=copy.deepcopy(r)
        bad["storage"]["live_checkpoint_end_unix_ms"]=14000
        with self.assertRaises(ValueError): w.reconcile(bad,s,0,100)
