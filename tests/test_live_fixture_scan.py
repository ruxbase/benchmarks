import hashlib
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
import dataset
import live_fixture_scan as f


class LiveFixtureScanTests(unittest.TestCase):
    def setUp(self):
        self.manifest=dataset.manifest_header("small",42,200)
        for t in dataset.TABLES:
            rows=list(dataset.rows(t,200,42))
            self.manifest["tables"][t]={"rows":len(rows),"sha256":hashlib.sha256(b"".join(map(dataset.encoded,rows))).hexdigest()}
        self.manifest["total_rows"]=1100

    def test_streamed_observed_hashes(self):
        for table in dataset.TABLES:
            self.assertEqual(f.verify_rows(table,self.manifest,dataset.rows(table,200,42)),self.manifest["tables"][table])

    def test_types_missing_extra_and_order_are_strict(self):
        rows=list(dataset.rows("posts",200,42))
        for bad in ([dict(rows[0],published=int(rows[0]["published"]))]+rows[1:],rows[:-1],rows+[rows[-1]],rows[::-1],
                    [dict(rows[0],unrecognized="secret")]+rows[1:]):
            with self.assertRaises(ValueError): f.verify_rows("posts",self.manifest,iter(bad))

    def test_sqlite_native_identity_and_boolean(self):
        row=next(dataset.rows("posts",200,42))
        actual={"id":1,"logical_id":row["id"],**{k:v for k,v in row.items() if k!="id"}}
        actual["published"]=int(row["published"])
        self.assertEqual(f.sqlite_row("posts",actual,1,{}),row)
        for bad in (dict(actual,id=2),dict(actual,published=2),dict(actual,extra=1)):
            with self.assertRaises(ValueError): f.sqlite_row("posts",bad,1,{})
        user=next(dataset.rows("users",200,42))
        native=bytes.fromhex("01"*16)
        actual={"id":1,"logical_id":user["id"],"auth_id":native,**{k:v for k,v in user.items() if k!="id"}}
        self.assertEqual(f.sqlite_row("users",actual,1,{user["id"]:native.hex()}),user)
        with self.assertRaises(ValueError): f.sqlite_row("users",actual,1,{user["id"]:"02"*16})

    def test_postgres_scan_checks_actual_mapping_and_all_fields(self):
        mapping={u["id"]:str(i+1) for i,u in enumerate(dataset.rows("users",200,42))}
        def sql(query):
            if "JOIN auth.users" in query:
                return "\n".join(json.dumps({"id":u["id"],"auth_id":mapping[u["id"]],"native_email":u["email"]})
                    for u in dataset.rows("users",200,42))
            table=next(t for t in dataset.TABLES if "public.bench_"+t+" ORDER BY" in query)
            return "\n".join(json.dumps(row) for row in dataset.rows(table,200,42))
        self.assertEqual(f.postgres_scan(sql,self.manifest,mapping),self.manifest["tables"])
        with self.assertRaises(ValueError): f.postgres_scan(sql,self.manifest,dict(mapping,u00000000000000="wrong"))

    def test_medium_mode_refuses_unshared_context_and_combination(self):
        from unittest.mock import patch
        with patch.dict("os.environ",{},clear=True):
            with self.assertRaises(ValueError): f.guard_medium(False)
        with patch.dict("os.environ",{"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted"}):
            f.guard_medium(False)
            with self.assertRaises(ValueError): f.guard_medium(True)

    def test_appwrite_bulk_payload_and_ack_exact(self):
        import seed_appwrite as a
        rows=list(dataset.rows("posts",200,42))[:2]
        payloads=[{"rowId":r["id"],"data":{k:v for k,v in r.items() if k!="id"},
                   "permissions":['read("user:owner")']} for r in rows]
        body=a.bulk_body(payloads)
        self.assertEqual(body["rows"][0]["$id"],rows[0]["id"])
        self.assertEqual(body["rows"][0]["$permissions"],payloads[0]["permissions"])
        self.assertNotIn("data",body["rows"][0])
        result={"total":2,"rows":body["rows"]}
        a.verify_bulk_ack(payloads,result)
        for bad in ({"total":2,"rows":body["rows"][:1]},
                    {"total":2,"rows":[body["rows"][0]]*2},
                    {"total":2,"rows":[dict(body["rows"][0],**{"$permissions":[]}),body["rows"][1]]}):
            with self.assertRaises(ValueError): a.verify_bulk_ack(payloads,bad)

    def test_appwrite_cursor_scan_reads_every_row_and_acl(self):
        import seed_appwrite as a
        import competitor_fixtures as c
        from urllib.parse import parse_qs,urlsplit
        from unittest.mock import patch
        mapping={u["id"]:u["id"] for u in dataset.rows("users",200,42)}
        payloads=list(c.appwrite_rows("posts",self.manifest,mapping))
        native=a.bulk_body(payloads[:100])["rows"]+a.bulk_body(payloads[100:])["rows"]
        def get(client,method,path,status,**kwargs):
            q=parse_qs(urlsplit(path).query)
            queries=[json.loads(v[0]) for k,v in q.items() if k.startswith("queries[")]
            cursor=next((x["values"][0] for x in queries if x["method"]=="cursorAfter"),None)
            page=[r for r in native if cursor is None or r["$id"]>cursor][:100]
            return {"total":len(native),"rows":page}
        with patch.object(a,"ok",side_effect=get):
            self.assertEqual(a.scan_table(None,"posts",self.manifest,mapping,"key"),self.manifest["tables"]["posts"])
            native[100]["$permissions"]=[]
            with self.assertRaises(ValueError): a.scan_table(None,"posts",self.manifest,mapping,"key")

    def test_ruxbase_scan_hashes_actual_projected_rows(self):
        import seed_ruxbase as r
        from unittest.mock import patch
        actual=[dict(x,collectionName="bench_posts") for x in dataset.rows("posts",200,42)]
        evidence={}
        with patch.object(r,"ok",return_value={"totalItems":200,"items":actual}):
            self.assertEqual(r.verify_table(None,"posts",self.manifest,"admin",evidence=evidence),200)
        self.assertEqual(evidence["posts"],self.manifest["tables"]["posts"])
        actual[0]["published"]=int(actual[0]["published"])
        with patch.object(r,"ok",return_value={"totalItems":200,"items":actual}):
            with self.assertRaises(r.SeedError): r.verify_table(None,"posts",self.manifest,"admin",evidence={})


    def test_appwrite_capped_total_does_not_replace_exact_cursor_scan(self):
        import seed_appwrite as a
        import competitor_fixtures as c
        from urllib.parse import parse_qs,urlsplit
        from unittest.mock import patch
        mapping={u["id"]:u["id"] for u in dataset.rows("users",200,42)}
        payloads=list(c.appwrite_rows("posts",self.manifest,mapping))
        native=a.bulk_body(payloads[:100])["rows"]+a.bulk_body(payloads[100:])["rows"]
        def get(client,method,path,status,**kwargs):
            q=parse_qs(urlsplit(path).query)
            queries=[json.loads(v[0]) for k,v in q.items() if k.startswith("queries[")]
            cursor=next((x["values"][0] for x in queries if x["method"]=="cursorAfter"),None)
            self.assertEqual(q["ttl"],["0"])
            self.assertEqual(q["total"],["true" if cursor is None else "false"])
            page=[r for r in native if cursor is None or r["$id"]>cursor][:100]
            return {"total":100 if cursor is None else 0,"rows":page}
        with patch.object(a,"LIST_COUNT_CAP",100), patch.object(a,"ok",side_effect=get):
            self.assertEqual(a.scan_table(None,"posts",self.manifest,mapping,"key"),self.manifest["tables"]["posts"])
            missing=native.pop()
            with self.assertRaises(ValueError):
                a.scan_table(None,"posts",self.manifest,mapping,"key")
            native.append(missing)
            native[-1]["$permissions"]=[]
            with self.assertRaises(ValueError):
                a.scan_table(None,"posts",self.manifest,mapping,"key")
