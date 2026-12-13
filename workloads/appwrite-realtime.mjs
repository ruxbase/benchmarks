// Native Appwrite 2.8.0 WebSocket ACL diagnostic, not a ranked write workload.
import { performance } from 'node:perf_hooks';
import { randomBytes } from 'node:crypto';
import { pathToFileURL } from 'node:url';
const project='rbbench-appwrite-ci', channel='databases.bench.tables.bench_posts.rows';
const fields=['tenant_id','author_id','category_id','title','body','n','published'];
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const SAFE_REASONS=new Set(['invalid frame','unexpected initial identity','authentication rejected',
  'subscription rejected','event queue overflow','unexpected message','native session rejected','native protocol error']);
function check(ok,reason){if(!ok)throw new Error(reason);}
function match(row,want){return row && row.$id===want.id&&fields.every(k=>Object.hasOwn(row,k)&&row[k]===want[k]);}
function acl(row,want){return Array.isArray(row.$permissions)&&JSON.stringify([...row.$permissions].sort())===JSON.stringify([...want].sort());}
export function reconcile(events,expected,starts){
  const seen=new Set(),latencies=[];
  for(const {name,data,received} of events){
    const row=data?.payload,key=JSON.stringify([name,row?.$id,row?.title]);
    check(Array.isArray(data?.events)&&data.events.includes(channel+'.'+row?.$id+'.update'),'invalid event name');
    check(Array.isArray(data.channels)&&data.channels.includes(channel),'invalid event channel');
    check(expected.has(key)&&match(row,expected.get(key)),'foreign or mismatched event');
    check(!seen.has(key),'duplicate event');
    seen.add(key);
    const ms=received-starts.get(JSON.stringify([row.$id,row.title]));
    check(Number.isFinite(ms)&&ms>=0,'invalid timing');latencies.push(ms);
  }
  check(seen.size===expected.size,'missing events');
  return {received_pairs:seen.size,missing:0,duplicates:0,unexpected:0,
    request_start_to_receive_ms:{min:Math.min(...latencies),max:Math.max(...latencies),mean:latencies.reduce((a,b)=>a+b,0)/latencies.length}};
}
class Subscriber{
  constructor(name,user,session,events){
    this.name=name;this.phase='connect';this.failure=null;this.ready=false;this.closing=false;
    this.socket=new WebSocket('ws://127.0.0.1:18080/v1/realtime?project='+project);
    const subscribe=()=>{
      this.phase='subscribe';
      this.socket.send(JSON.stringify({type:'subscribe',data:[{subscriptionId:'bench-'+name,channels:[channel],queries:[]}]}));
    };
    this.socket.addEventListener('message',e=>{
      try{
        check(typeof e.data==='string'&&e.data.length<=131072,'invalid frame');
        const m=JSON.parse(e.data);
        if(m.type==='error'){
          // Only fixed categories, never raw server text or credential material.
          check(false,this.phase==='authenticate'?'native session rejected':'native protocol error');
        }else if(m.type==='connected'&&this.phase==='connect'){
          check(m.data?.user===null,'unexpected initial identity');
          if(user){
            this.phase='authenticate';
            this.socket.send(JSON.stringify({type:'authentication',data:{session}}));
          }else subscribe();
        }else if(m.type==='response'&&this.phase==='authenticate'){
          check(m.data?.to==='authentication'&&m.data.success===true&&m.data.user?.$id===user,'authentication rejected');
          subscribe();
        }else if(m.type==='response'&&this.phase==='subscribe'){
          const sub=m.data?.subscriptions;
          check(m.data?.to==='subscribe'&&m.data.success===true&&Array.isArray(sub)&&sub.length===1&&
            sub[0].subscriptionId==='bench-'+name&&sub[0].channels.includes(channel),'subscription rejected');
          this.ready=true;this.phase='observe';
        }else if(m.type==='event'&&this.ready){
          check(events.length<128,'event queue overflow');
          events.push({name,data:m.data,received:performance.now()});
        }else check(false,'unexpected message');
      }catch(err){this.failure=SAFE_REASONS.has(err?.message)?err.message:'protocol assertion at '+this.phase;}
    });
    this.socket.addEventListener('error',()=>{if(!this.closing)this.failure='socket error';});
    this.socket.addEventListener('close',()=>{if(!this.closing)this.failure='unexpected close';});
  }
  close(){this.closing=true;this.socket.close();}
}
async function run(input,evidence){
  check(process.env.GITHUB_ACTIONS==='true'&&process.env.RUNNER_ENVIRONMENT==='github-hosted','CI only');
  check(Array.isArray(input.rows)&&input.rows.length===2&&input.rows[0].tenant_id!==input.rows[1].tenant_id,'invalid fixture');
  check(Array.isArray(input.users)&&input.users.length===3&&Array.isArray(input.sessions)&&input.sessions.length===3&&
        input.sessions.every(s=>typeof s==='string'&&s.length>0&&s.length<=2048)&&typeof input.key==='string'&&input.key.length>0,'invalid input');
  check(Array.isArray(input.permissions)&&input.permissions.length===2,'missing ACL evidence');
  const rows=input.rows,events=[],subs=[],expected=new Map(),starts=new Map(),changed=new Set();
  const verifyStreams=()=>check(subs.every(s=>!s.failure),'stream failure');
  async function api(method,row,title){
    check(/^p[0-9a-f]{14}$/.test(row.id),'invalid synthetic ID');
    const r=await fetch('http://127.0.0.1:18080/v1/tablesdb/bench/tables/bench_posts/rows/'+row.id,
      {method,headers:{'X-Appwrite-Project':project,'X-Appwrite-Key':input.key,'Content-Type':'application/json'},
       redirect:'error',signal:AbortSignal.timeout(2500),body:method==='PATCH'?JSON.stringify({data:{title}}):undefined});
    check(r.status===200,'producer request failed');
    const text=await r.text();check(text.length<=131072,'oversized API reply');return JSON.parse(text);
  }
  async function verify(row,tenant){const got=await api('GET',row);check(match(got,row)&&acl(got,input.permissions[tenant]),'readback or ACL mismatch');}
  try{
    evidence.phase='subscribe';
    for(let i=0;i<3;i++)subs.push(new Subscriber(['A1','A2','B1'][i],input.users[i],input.sessions[i],events));
    subs.push(new Subscriber('anon',null,null,events));
    const deadline=performance.now()+18000;
    while(!subs.every(s=>s.ready)){verifyStreams();check(performance.now()<deadline,'readiness timeout');await sleep(100);}
    evidence.ready_subscribers=3;evidence.ready_anonymous_observer=1;
    evidence.phase='mutate';
    const nonce=randomBytes(6).toString('hex');
    for(let step=0;step<2;step++)for(let tenant=0;tenant<2;tenant++){
      verifyStreams();
      const row=rows[tenant],title='Bench appwrite realtime '+nonce+' '+step+' '+tenant,want={...row,title};
      starts.set(JSON.stringify([row.id,title]),performance.now());
      for(const name of tenant===0?['A1','A2']:['B1'])expected.set(JSON.stringify([name,row.id,title]),want);
      changed.add(tenant);
      const got=await api('PATCH',row,title);
      check(match(got,want)&&acl(got,input.permissions[tenant]),'mutation mismatch');
      await verify(want,tenant);evidence.acknowledged_mutations++;
    }
    evidence.phase='observe';await sleep(4000);verifyStreams();
    evidence.expected_pairs=expected.size;evidence.received_frames=events.length;
    evidence.frames_by_subscriber=Object.fromEntries(subs.map(s=>[s.name,events.filter(e=>e.name===s.name).length]));
    Object.assign(evidence,reconcile(events,expected,starts));evidence.phase='restore';
  }finally{
    evidence.streams=subs.map(s=>({name:s.name,phase:s.phase,ready:s.ready,failure:s.failure}));
    for(const sub of subs)sub.close();
    let failed=false;
    for(const tenant of changed)try{
      const row=rows[tenant],got=await api('PATCH',row,row.title);
      check(match(got,row)&&acl(got,input.permissions[tenant]),'restore mismatch');
      await verify(row,tenant);evidence.restored_posts++;
    }catch{failed=true;}
    check(!failed,'restoration failed');
  }
  check(evidence.acknowledged_mutations===4&&evidence.restored_posts===2,'incomplete mutations');
  evidence.status='DIAGNOSTIC_PASS';evidence.phase='complete';
}
if(import.meta.url===pathToFileURL(process.argv[1]||'').href){
  const evidence={kind:'APPWRITE_REALTIME_DIAGNOSTIC',status:'INCOMPLETE',ranked_ready:false,
    producer:'scoped_setup_key_diagnostic_only',native_mixed_enabled:false,node:process.versions.node,phase:'input',
    acknowledged_mutations:0,restored_posts:0};
  try{
    let raw='';for await(const chunk of process.stdin){raw+=chunk;check(raw.length<=65536,'input too large');}
    await run(JSON.parse(raw),evidence);
  }catch{evidence.failure='diagnostic failed at '+evidence.phase;}
  console.log(JSON.stringify(evidence));process.exit(evidence.status==='DIAGNOSTIC_PASS'?0:2);
}
