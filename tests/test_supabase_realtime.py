import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"),"Node unavailable")
class SupabaseRealtimeTests(unittest.TestCase):
    def test_exact_event_reconciliation(self):
        module=(Path(__file__).resolve().parents[1]/"workloads/supabase-realtime.mjs").as_uri()
        script=r"""
import {reconcile} from MODULE;
import assert from 'node:assert/strict';
const row={id:'p0',tenant_id:'t0',author_id:'u0',category_id:'g0',title:'x',body:'y',n:1,published:true};
const key=JSON.stringify(['A1','p0','x']);
const expected=new Map([[key,row]]),starts=new Map([[JSON.stringify(['p0','x']),10]]);
const event={name:'A1',payload:{data:{schema:'public',table:'bench_posts',type:'UPDATE',record:row}},received:11};
assert.equal(reconcile([event],expected,starts).received_pairs,1);
for(const events of [[],[event,event],[{...event,name:'anon'}],[{...event,name:'B1'}],
  [{...event,payload:{data:{...event.payload.data,record:{...row,title:'wrong'}}}}]]){
  assert.throws(()=>reconcile(events,expected,starts));
}
""".replace("MODULE",repr(module))
        subprocess.run(["node","--input-type=module","-e",script],check=True,timeout=10,capture_output=True)
