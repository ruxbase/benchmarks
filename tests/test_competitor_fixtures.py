import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import competitor_fixtures as c
import dataset


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        p = patch.object(dataset, "load_profiles", return_value={"dataset_rows":{"small":200}})
        p.start()
        self.addCleanup(p.stop)
        self.manifest = dataset.generate(self.root/"fixture")
        self.users = c.canonical_users(self.manifest)

    def mapping(self, platform):
        return {u["id"]: ("user"+str(i) if platform=="appwrite" else f"{i+1:032x}") for i,u in enumerate(self.users)}

    def test_appwrite_all_rows_and_permissions(self):
        m = self.mapping("appwrite")
        path = self.root/"map.json"
        path.write_text(json.dumps(m))
        r = c.export("appwrite", self.root/"fixture",path,self.root/"out",True)
        self.assertEqual(r["rows"],1100)
        self.assertFalse(r["ranked_ready"])
        for t in dataset.TABLES:
            rows = [json.loads(x) for x in (self.root/"out"/f"{t}.jsonl").read_text().splitlines()]
            expected = list(dataset.rows(t,200,42))
            self.assertEqual(len(rows),len(expected))
            for a,b in zip(rows,expected):
                self.assertEqual({"id":a["rowId"],**a["data"]},b)
                tenant = b["id"] if t=="tenants" else b["tenant_id"]
                readers = [m[b["id"]]] if t=="users" else [m[u["id"]] for u in self.users if u["tenant_id"]==tenant]
                self.assertEqual(a["permissions"],[f'read("user:{u}")' for u in readers])
        self.assertEqual(json.loads((self.root/"out"/"table-contract.json").read_text())["table_permissions"],[])

    def test_trailbase_real_sqlite_and_fk(self):
        m = self.mapping("trailbase")
        path = self.root/"map.json"
        path.write_text(json.dumps(m))
        c.export("trailbase",self.root/"fixture",path,self.root/"out",True)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE _user(id BLOB PRIMARY KEY,email TEXT,admin INTEGER NOT NULL)")
        db.executemany("INSERT INTO _user VALUES(?,?,0)",[(bytes.fromhex(m[u["id"]]),u["email"]) for u in self.users])
        db.commit()
        db.executescript((self.root/"out"/"seed.sql").read_text())
        db.row_factory = sqlite3.Row
        for t in dataset.TABLES:
            rows = db.execute(f"SELECT * FROM bench_{t} ORDER BY id").fetchall()
            expected = list(dataset.rows(t,200,42))
            self.assertEqual(len(rows),len(expected))
            for i,(a,b) in enumerate(zip(rows,expected),1):
                self.assertEqual(a["id"],i)
                self.assertEqual(a["logical_id"],b["id"])
                for k,v in b.items():
                    if k!="id":
                        self.assertEqual(a[k],v)
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE bench_posts SET tenant_id='t00000000000001' WHERE id=1")
        rules=(self.root/"out"/"record-apis.textproto").read_text()
        self.assertEqual(rules.count("acl_authenticated: READ"),4)
        self.assertNotIn('table_name: "bench_users"',rules)
        self.assertNotIn("excluded_columns",rules)
        self.assertNotIn("acl_world",rules)
        self.assertEqual(rules.count("acl_authenticated: UPDATE"),1)
        self.assertEqual(rules.count("update_access_rule:"),1)
        self.assertIn("_ROW_.author_id",rules)
        for field in ("id","logical_id","tenant_id","author_id","category_id"):
            self.assertIn("NOT (\'"+field+"\' IN _REQ_FIELDS_)",rules)
        for statement in ("UPDATE bench_posts SET author_id=\'u00000000000001\' WHERE id=1",
                          "UPDATE bench_posts SET category_id=\'g00000000000001\' WHERE id=1",
                          "UPDATE bench_posts SET logical_id=\'p000000000fffff\' WHERE id=1",
                          "UPDATE bench_posts SET id=999999 WHERE id=1"):
            with self.assertRaisesRegex(sqlite3.IntegrityError,"benchmark post identity immutable"):
                db.execute(statement)
        original=db.execute("SELECT title FROM bench_posts WHERE id=1").fetchone()[0]
        db.execute("UPDATE bench_posts SET title=\'changed\' WHERE id=1")
        self.assertEqual(db.execute("SELECT title FROM bench_posts WHERE id=1").fetchone()[0],"changed")
        db.execute("UPDATE bench_posts SET title=? WHERE id=1",(original,))

    def test_trailbase_auth_mismatch_rollback(self):
        m=self.mapping("trailbase")
        path=self.root/"map.json"
        path.write_text(json.dumps(m))
        c.export("trailbase",self.root/"fixture",path,self.root/"out",True)
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE _user(id BLOB PRIMARY KEY,email TEXT,admin INTEGER NOT NULL)")
        db.executemany("INSERT INTO _user VALUES(?,?,0)",[(bytes.fromhex(m[u["id"]]),"wrong@example.invalid") for u in self.users])
        db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            db.executescript((self.root/"out"/"seed.sql").read_text())
        db.rollback()
        self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='bench_posts'").fetchone())

    def test_invalid_mapping_and_confirmation(self):
        m=self.mapping("appwrite")
        keys=list(m)
        m[keys[0]]=m[keys[1]]
        with self.assertRaises(ValueError):
            c.user_map(self.manifest,m,"appwrite")
        with self.assertRaises(ValueError):
            c.export("appwrite",self.root/"fixture",self.root/"missing",self.root/"out")


if __name__=="__main__":
    unittest.main()
