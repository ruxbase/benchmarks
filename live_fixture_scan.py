"""Read-only persisted fixture content verification, separate from timed workloads."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3

import dataset
import lan_diagnostic_authorization
import vps_medium_authorization


def need(ok,msg):
    if not ok: raise ValueError(msg)


def guard_medium(shared, project=None, vps_facts=None, environ=None):
    """Allow medium seed-only on a fresh GitHub-hosted runner, on the pinned VPS SUT, or on the
    pinned local LAN SUT, each with its own explicit owner authorization marker. The LAN flag is
    selected only when set, and never falls back to the VPS checks. GITHUB_* variables are never
    substituted for the VPS or LAN checks."""
    environ=os.environ if environ is None else environ
    if environ.get("GITHUB_ACTIONS")=="true" and environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and not shared:
        return
    if lan_diagnostic_authorization.ENV_FLAG in environ:
        identity=lan_diagnostic_authorization.load_identity()
        containers=(lambda: lan_diagnostic_authorization.inspect_containers(project)) if project else []
        lan_diagnostic_authorization.check(environ,shared,lan_diagnostic_authorization.read_machine_id(),
                                           containers,identity,project)
        return
    identity=vps_medium_authorization.load_identity()
    vps_medium_authorization.check(environ,shared,vps_facts or vps_medium_authorization.read_host_facts,identity,project=project)


def verify_rows(table,manifest,observed):
    actual=iter(observed)
    h=hashlib.sha256()
    count=0
    for expected in dataset.rows(table,manifest["post_count"],manifest["seed"]):
        row=next(actual,None)
        need(isinstance(row,dict) and set(row)==set(expected),"observed row shape mismatch")
        line=dataset.encoded(row)
        need(line==dataset.encoded(expected),"observed row content mismatch")
        h.update(line)
        count+=1
    need(next(actual,None) is None,"extra observed row")
    result={"rows":count,"sha256":h.hexdigest()}
    need(result==manifest["tables"][table],"observed table digest mismatch")
    return result


def sqlite_row(table,row,index,mapping):
    row=dict(row)
    need(type(row.get("id")) is int and row["id"]==index,"native integer identity mismatch")
    row["id"]=row.pop("logical_id")
    if table=="users":
        auth=row.pop("auth_id")
        need(type(auth) is bytes and auth.hex()==mapping.get(row["id"]),"native auth mapping mismatch")
    if table=="posts":
        need(type(row["published"]) is int and row["published"] in (0,1),"invalid native boolean")
        row["published"]=bool(row["published"])
    expected=set(next(dataset.rows(table,100,42)))
    need(set(row)==expected,"unexpected SQLite columns")
    return row


def sqlite_scan(dbpath,manifest,mapping):
    path=Path(dbpath)
    need(path.is_file() and not path.is_symlink(),"regular SQLite file required")
    with sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        auth=db.execute("SELECT b.logical_id,b.auth_id,b.email,a.email AS native_email,a.admin FROM bench_users b LEFT JOIN _user a ON a.id=b.auth_id ORDER BY b.logical_id")
        users=list(dataset.rows("users",manifest["post_count"],manifest["seed"]))
        for u in users:
            got=auth.fetchone()
            need(got is not None and got["logical_id"]==u["id"] and got["auth_id"].hex()==mapping[u["id"]]
                 and got["email"]==got["native_email"]==u["email"] and got["admin"]==0,"native auth association mismatch")
        need(auth.fetchone() is None,"extra native auth association")
        need(db.execute("PRAGMA foreign_key_check").fetchone() is None,"native foreign key violation")
        result={}
        for table in dataset.TABLES:
            cursor=db.execute("SELECT * FROM bench_"+table+" ORDER BY logical_id")
            result[table]=verify_rows(table,manifest,(sqlite_row(table,row,i,mapping) for i,row in enumerate(cursor,1)))
        return result


def postgres_scan(sql,manifest,mapping):
    # Queries are read-only, on the existing disposable DB, outside timing.
    # Each statement sees its own snapshot; caller must keep fixture quiescent.
    users=iter(dataset.rows("users",manifest["post_count"],manifest["seed"]))
    for line in sql("SELECT row_to_json(q) FROM (SELECT b.id,b.auth_id,a.email AS native_email FROM public.bench_users b LEFT JOIN auth.users a ON a.id=b.auth_id ORDER BY b.id) q;").splitlines():
        u=next(users,None)
        got=json.loads(line)
        need(u is not None and got=={"id":u["id"],"auth_id":mapping[u["id"]],"native_email":u["email"]},"native auth association mismatch")
    need(next(users,None) is None,"missing native auth association")
    result={}
    for table in dataset.TABLES:
        cols=list(next(dataset.rows(table,100,42)))
        query="SELECT row_to_json(q) FROM (SELECT "+",".join(cols)+" FROM public.bench_"+table+" ORDER BY id) q;"
        result[table]=verify_rows(table,manifest,(json.loads(line) for line in sql(query).splitlines()))
    return result
