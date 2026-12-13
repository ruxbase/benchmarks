import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"),"Node unavailable")
class AppwriteRealtimeTests(unittest.TestCase):
    def test_exact_event_reconciliation(self):
        module=(Path(__file__).resolve().parents[1]/"workloads/appwrite-realtime.mjs").as_uri()
        script=r"""
import {reconcile} from MODULE;
import assert from 'node:assert/strict';
const row={id:'p00000000000000',tenant_id:'t0',author_id:'u0',category_id:'g0',title:'x',body:'y',n:1,published:true};
const channel='databases.bench.tables.bench_posts.rows';
const expected=new Map([[JSON.stringify(['A1',row.id,row.title]),row]]);
const starts=new Map([[JSON.stringify([row.id,row.title]),10]]);
const e={name:'A1',data:{events:[channel+'.'+row.id+'.update'],channels:[channel],payload:{...row,$id:row.id}},received:11};
assert.equal(reconcile([e],expected,starts).received_pairs,1);
for(const events of [[],[e,e],[{...e,name:'B1'}],[{...e,name:'anon'}],
  [{...e,data:{...e.data,events:['wrong']}}],[{...e,data:{...e.data,payload:{...e.data.payload,title:'wrong'}}}]]){
  assert.throws(()=>reconcile(events,expected,starts));
}
""".replace("MODULE",repr(module))
        subprocess.run(["node","--input-type=module","-e",script],check=True,timeout=10,capture_output=True)
