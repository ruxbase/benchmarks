import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"),"Node unavailable")
class SupabaseRealtimeTests(unittest.TestCase):
    def test_exact_event_reconciliation(self):
        module=(Path(__file__).resolve().parents[1]/"workloads/supabase-realtime.mjs").as_uri()
        script=r"""
import {reconcile,reconcileRestoration} from MODULE;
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
const restored={...row,title:'original'};
const restoredEvent={...event,payload:{data:{...event.payload.data,record:restored}},received:21};
const restoreExpected=new Map([[JSON.stringify(['A1','p0','original']),restored]]);
const restoreStarts=new Map([[JSON.stringify(['p0','original']),20]]);
assert.equal(reconcileRestoration([event,restoredEvent],1,expected,starts,restoreExpected,restoreStarts).received_pairs,1);
// No prior-generation or late measured event can be discarded to obtain PASS.
for(const frames of [[event],[event,restoredEvent,event],[event,restoredEvent,restoredEvent],
  [restoredEvent,event,restoredEvent],[event,{...restoredEvent,name:'anon'}]]){
  assert.throws(()=>reconcileRestoration(frames,1,expected,starts,restoreExpected,restoreStarts));
}
""".replace("MODULE",repr(module))
        subprocess.run(["node","--input-type=module","-e",script],check=True,timeout=10,capture_output=True)

    def test_fixed_gateway_route_and_credentials(self):
        module=(Path(__file__).resolve().parents[1]/"workloads/supabase-realtime.mjs").as_uri()
        script=r"""
import {transport} from MODULE;
import assert from 'node:assert/strict';
const direct=transport(undefined,'anon-key'),gw=transport('official_envoy_gateway','anon-key');
assert.equal(direct.rest,'http://127.0.0.1:18300/bench_posts');
assert.equal(new URL(direct.websocket).pathname,'/socket/websocket');
assert.equal(gw.rest,'http://127.0.0.1:18080/rest/v1/bench_posts');
assert.equal(new URL(gw.websocket).origin,'ws://127.0.0.1:18080');
assert.equal(new URL(gw.websocket).pathname,'/realtime/v1/websocket');
assert.equal(new URL(gw.websocket).searchParams.get('apikey'),'anon-key');
assert.deepEqual(gw.headers('owner-token'),{Authorization:'Bearer owner-token',apikey:'anon-key'});
assert.deepEqual(direct.headers('owner-token'),{Authorization:'Bearer owner-token'});
for(const bad of ['https://external.invalid',null,'native_api',{}])assert.throws(()=>transport(bad,'anon-key'));
""".replace("MODULE",repr(module))
        subprocess.run(["node","--input-type=module","-e",script],check=True,timeout=10,capture_output=True)

    def test_private_gateway_literal_only(self):
        module=(Path(__file__).resolve().parents[1]/"workloads/supabase-realtime.mjs").as_uri()
        script=r"""
import {transport} from MODULE;
import assert from 'node:assert/strict';
const route=transport('private_official_envoy_gateway','anon','http://10.1.2.3:18080');
assert.equal(route.rest,'http://10.1.2.3:18080/rest/v1/bench_posts');
assert.equal(new URL(route.websocket).origin,'ws://10.1.2.3:18080');
for(const bad of ['http://127.0.0.1:18080','http://8.8.8.8:18080','http://10.1.2.3:80',
 'http://10.1.2.3:18080/','http://10.1.2.3:18080/path','http://10.1.2.3:18080@8.8.8.8',
 'http://010.1.2.3:18080','http://172.32.0.1:18080','https://10.1.2.3:18080']) {
 assert.throws(()=>transport('private_official_envoy_gateway','anon',bad));
}
assert.throws(()=>transport('official_envoy_gateway','anon','http://10.1.2.3:18080'));
""".replace("MODULE",repr(module))
        subprocess.run(["node","--input-type=module","-e",script],check=True,timeout=10,capture_output=True)
