"""Actual medium-sized offline export/import preparation; no platform admission."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import competitor_fixtures as c
import dataset
import fixture_admission as f
import seed_supabase

def run(root):
    root=Path(root)
    root.mkdir(mode=0o700,exist_ok=False)
    m=dataset.generate(root/"fixture","medium",42)
    assert f.fixture(root/"fixture")==m
    users=c.canonical_users(m)
    ids={u["id"]:u["id"] for u in users}
    native={u["id"]:f"{i+1:032x}" for i,u in enumerate(users)}
    pg={u["id"]:str(uuid.UUID(int=i+1)) for i,u in enumerate(users)}
    for platform,mapping in (("appwrite",ids),("trailbase",native),("supabase",pg)):
        (root/(platform+"-map.json")).write_text(json.dumps(mapping))
    app=c.export("appwrite",root/"fixture",root/"appwrite-map.json",root/"appwrite",True)
    trail=c.export("trailbase",root/"fixture",root/"trailbase-map.json",root/"trailbase",True)
    supa=seed_supabase.export_sql(root/"fixture",root/"supabase-map.json",root/"supabase.sql",True)
    # Verify actual Appwrite row payload and exact read-only ACLs; no runtime.
    for table in dataset.TABLES:
        with (root/"appwrite"/(table+".jsonl")).open() as raw:
            for expected in c.appwrite_rows(table,m,ids):
                assert json.loads(raw.readline())==expected
            assert not raw.read(1)
    # Actual SQLite import with synthetic auth shim, not a running TrailBase.
    db=sqlite3.connect(root/"trailbase.sqlite")
    try:
        db.execute("CREATE TABLE _user(id BLOB PRIMARY KEY,email TEXT,admin INTEGER NOT NULL)")
        db.executemany("INSERT INTO _user VALUES(?,?,0)",[(bytes.fromhex(native[u["id"]]),u["email"]) for u in users])
        db.commit()
        db.executescript((root/"trailbase"/"seed.sql").read_text())
        assert db.execute("PRAGMA foreign_key_check").fetchone() is None
        db.row_factory=sqlite3.Row
        scan=root/"sqlite-scan"
        scan.mkdir(mode=0o700)
        for table in dataset.TABLES:
            with (scan/(table+".jsonl")).open("xb") as out:
                for raw in db.execute("SELECT * FROM bench_"+table+" ORDER BY logical_id"):
                    row=dict(raw)
                    row["id"]=row.pop("logical_id")
                    if table=="users": row.pop("auth_id")
                    if table=="posts": row["published"]=bool(row["published"])
                    out.write(dataset.encoded(row))
        verified=f.verify_scan(scan,m)
    finally:
        db.close()
    result={"kind":"MEDIUM_FIXTURE_PREPARATION","status":"OFFLINE_PREPARATION_VERIFIED",
            "ranked_ready":False,"fixture":m,"sqlite_verified_tables":verified,
            "appwrite_payload_rows":app["rows"],"supabase_sql_sha256":supa["sql_sha256"],
            "trailbase_export_sha256":trail["files_sha256"]["seed.sql"],
            "actual_platform_seed":"NOT_RUN","auth_shims":"SYNTHETIC_ONLY"}
    (root/"receipt.json").write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")
    print(json.dumps(result,indent=2))

if __name__=="__main__":
    run(sys.argv[1])
