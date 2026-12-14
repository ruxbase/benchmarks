// Native Phoenix v1 / Postgres Changes diagnostic. Node >=22, no external deps.
import { performance } from 'node:perf_hooks';
import { randomBytes } from 'node:crypto';
import { pathToFileURL } from 'node:url';

const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const check=(ok,reason)=>{if(!ok)throw new Error(reason);};
const fields=['id','tenant_id','author_id','category_id','title','body','n','published'];
const exact=(row,want)=>row && fields.every(k=>Object.hasOwn(row,k)&&row[k]===want[k]);
const topic='realtime:bench-diagnostic';
const subscription={event:'UPDATE',schema:'public',table:'bench_posts'};

export function reconcile(events,expected,starts){
  const seen=new Set(), latency=[];
  for(const {name,payload,received} of events){
    const data=payload?.data;
    check(data?.schema==='public'&&data.table==='bench_posts'&&data.type==='UPDATE'&&!data.errors?.length,'invalid event envelope');
    const row=data.record,key=JSON.stringify([name,row?.id,row?.title]);
    check(expected.has(key)&&exact(row,expected.get(key)),'foreign or mismatched event');
    check(!seen.has(key),'duplicate event');
    seen.add(key);
    const elapsed=received-starts.get(JSON.stringify([row.id,row.title]));
    check(Number.isFinite(elapsed)&&elapsed>=0,'invalid timing');
    latency.push(elapsed);
  }
  check(seen.size===expected.size,'missing events');
  return {received_pairs:seen.size,missing:0,duplicates:0,unexpected:0,
    request_start_to_receive_ms:{min:Math.min(...latency),mean:latency.reduce((a,b)=>a+b,0)/latency.length,max:Math.max(...latency)}};
}

// Validate both generations without filtering unexpected or late measured frames.
export function reconcileRestoration(events,boundary,expected,starts,restoreExpected,restoreStarts){
  check(Number.isInteger(boundary)&&boundary>=0&&boundary<=events.length,'invalid observation boundary');
  reconcile(events.slice(0,boundary),expected,starts);
  return reconcile(events.slice(boundary),restoreExpected,restoreStarts);
}

// Explicit private literal only; Python launcher verifies live host/link admission.
export function transport(topology,anon,remoteOrigin){
  check(typeof anon==='string'&&anon.length>0&&anon.length<=8192&&!/[\r\n]/.test(anon),'invalid anonymous key');
  if(topology==='private_official_envoy_gateway'){
    check(typeof remoteOrigin==='string','private origin required');
    const m=/^http:\/\/([0-9]{1,3}(?:\.[0-9]{1,3}){3}):([0-9]{4,5})$/.exec(remoteOrigin);
    check(m!==null,'invalid private origin');
    const octets=m[1].split('.').map(Number),port=Number(m[2]);
    check(octets.every(x=>Number.isInteger(x)&&x>=0&&x<=255)&&octets.join('.')===m[1]
       &&String(port)===m[2]&&port>=1024&&port<=65535,'invalid private address or port');
    const [a,b]=octets;
    check(a===10||(a===172&&b>=16&&b<=31)||(a===192&&b===168),'RFC1918 required');
    return {websocket:remoteOrigin.replace('http:','ws:')+'/realtime/v1/websocket?vsn=1.0.0&apikey='+encodeURIComponent(anon),
      rest:remoteOrigin+'/rest/v1/bench_posts',headers:token=>({Authorization:'Bearer '+token,apikey:anon})};
  }
  check(remoteOrigin===undefined&&(topology===undefined||topology==='official_envoy_gateway'),'unsupported topology');
  const gateway=topology==='official_envoy_gateway';
  const websocket=(gateway?'ws://127.0.0.1:18080/realtime/v1/websocket':'ws://realtime-dev.localhost:18401/socket/websocket')+'?vsn=1.0.0&apikey='+encodeURIComponent(anon);
  return {websocket,rest:gateway?'http://127.0.0.1:18080/rest/v1/bench_posts':'http://127.0.0.1:18300/bench_posts',
    headers:token=>gateway?{Authorization:'Bearer '+token,apikey:anon}:{Authorization:'Bearer '+token}};
}

class Subscriber {
  constructor(name,token,route,events) {
    this.name=name; this.joined=false; this.subscribed=false; this.failure=null; this.closing=false; this.id=null;
    this.socket=new WebSocket(route.websocket);
    this.socket.addEventListener('open',()=>this.socket.send(JSON.stringify({topic,event:'phx_join',ref:'1',join_ref:'1',
      payload:{access_token:token,config:{broadcast:{ack:false,self:false},presence:{enabled:false},postgres_changes:[subscription],private:false}}})));
    this.socket.addEventListener('message',e=>{
      try {
        check(typeof e.data==='string'&&e.data.length<=131072,'invalid frame');
        const m=JSON.parse(e.data);
        check(m.topic===topic||m.topic==='phoenix','unexpected topic');
        if(m.event==='phx_reply'&&m.ref==='1'){
          const p=m.payload?.response?.postgres_changes;
          check(m.payload.status==='ok'&&Array.isArray(p)&&p.length===1&&Number.isInteger(p[0].id)
            &&p[0].event==='UPDATE'&&p[0].schema==='public'&&p[0].table==='bench_posts','join rejected');
          this.id=p[0].id; this.joined=true;
        } else if(m.event==='system'){
          check(m.payload?.status==='ok','system error');
          if(m.payload.extension==='postgres_changes') this.subscribed=true;
        } else if(m.event==='postgres_changes'){
          check(Array.isArray(m.payload?.ids)&&m.payload.ids.includes(this.id),'unbound subscription event');
          check(events.length<128,'event queue overflow');
          events.push({name,payload:m.payload,received:performance.now()});
        } else if(m.event==='phx_reply'&&m.topic==='phoenix'&&m.ref==='heartbeat'){
          check(m.payload?.status==='ok','heartbeat failed');
        } else {
          check(['presence_state','presence_diff'].includes(m.event),'unexpected frame');
        }
      } catch(err){this.failure=err.message;}
    });
    this.socket.addEventListener('error',()=>{if(!this.closing)this.failure='socket error';});
    this.socket.addEventListener('close',()=>{if(!this.closing)this.failure='unexpected close';});
  }
  heartbeat(){if(this.socket.readyState===WebSocket.OPEN)this.socket.send(JSON.stringify({topic:'phoenix',event:'heartbeat',payload:{},ref:'heartbeat'}));}
  async close(){
    this.closing=true;
    if(this.socket.readyState===WebSocket.CLOSED)return;
    await new Promise((resolve,reject)=>{
      const timeout=setTimeout(()=>reject(new Error('socket close timeout')),3000);
      this.socket.addEventListener('close',()=>{clearTimeout(timeout);resolve();},{once:true});
      this.socket.close();
    });
  }
}

async function run(input,evidence) {
  check(Array.isArray(input.rows)&&input.rows.length===2&&input.rows[0].tenant_id!==input.rows[1].tenant_id,'invalid fixture');
  check(Array.isArray(input.tokens)&&input.tokens.length===3&&input.tokens.every(t=>typeof t==='string'&&t.length>0)&&typeof input.anon==='string','invalid credentials');
  const route=transport(input.topology,input.anon,input.remote_origin);
  evidence.topology=input.topology===undefined?'direct_backend':input.topology;
  const rows=input.rows,tokens=[input.tokens[0],input.tokens[2]],events=[],expected=new Map(),starts=new Map(),subs=[],changed=new Set();
  let timer, boundary=null;
  const restoreExpected=new Map(),restoreStarts=new Map();
  const verifyStreams=()=>check(subs.every(s=>!s.failure),'subscription stream failure');
  async function api(method,row,token,title){
    const u=new URL(route.rest);
    u.searchParams.set('id','eq.'+row.id);u.searchParams.set('select',fields.join(','));
    const r=await fetch(u,{method,headers:{...route.headers(token),'Content-Type':'application/json',Prefer:'return=representation'},
      redirect:'error',signal:AbortSignal.timeout(3000),body:method==='PATCH'?JSON.stringify({title}):undefined});
    check(r.status===200,'data API request failed');
    const text=await r.text();check(text.length<=131072,'oversized data reply');
    return JSON.parse(text);
  }
  async function verify(row,token){const data=await api('GET',row,token);check(Array.isArray(data)&&data.length===1&&exact(data[0],row),'readback mismatch');}
  try {
    evidence.phase='subscribe';
    for(const [name,token] of [['A1',input.tokens[0]],['A2',input.tokens[1]],['B1',input.tokens[2]],['anon',input.anon]])subs.push(new Subscriber(name,token,route,events));
    timer=setInterval(()=>subs.forEach(s=>s.heartbeat()),10000);
    const deadline=performance.now()+25000;
    while(!subs.every(s=>s.joined&&s.subscribed)){
      verifyStreams();check(performance.now()<deadline,'subscription readiness timeout');await sleep(100);
    }
    evidence.ready_subscribers=3;evidence.ready_anonymous_observer=1;
    evidence.phase='mutate';
    const nonce=randomBytes(6).toString('hex');
    for(let step=0;step<2;step++)for(let tenant=0;tenant<2;tenant++){
      verifyStreams();
      const row=rows[tenant],title='Bench realtime '+nonce+' '+step+' '+tenant,want={...row,title};
      starts.set(JSON.stringify([row.id,title]),performance.now());
      for(const name of tenant===0?['A1','A2']:['B1'])expected.set(JSON.stringify([name,row.id,title]),want);
      changed.add(tenant);
      const result=await api('PATCH',row,tokens[tenant],title);
      check(Array.isArray(result)&&result.length===1&&exact(result[0],want),'mutation mismatch');
      await verify(want,tokens[tenant]);evidence.acknowledged_mutations++;
    }
    evidence.phase='observe';
    await sleep(4000);
    verifyStreams();
    evidence.expected_pairs=expected.size;evidence.received_frames=events.length;
    evidence.frames_by_subscriber=Object.fromEntries(subs.map(s=>[s.name,events.filter(e=>e.name===s.name).length]));
    Object.assign(evidence,reconcile(events,expected,starts));
    boundary=events.length;
    evidence.phase='restore';
  } finally {
    let failure=false;
    try{
      // Keep the old subscriptions alive until exact restore WAL events arrive.
      // A successful REST readback alone does not prove Realtime has drained WAL.
      for(const tenant of changed)try{
        const row=rows[tenant];
        restoreStarts.set(JSON.stringify([row.id,row.title]),performance.now());
        for(const name of tenant===0?['A1','A2']:['B1'])restoreExpected.set(JSON.stringify([name,row.id,row.title]),row);
        const result=await api('PATCH',row,tokens[tenant],row.title);
        check(Array.isArray(result)&&result.length===1&&exact(result[0],row),'restore mismatch');
        await verify(row,tokens[tenant]);evidence.restored_posts++;
      }catch{failure=true;}
      check(!failure,'restoration failed');
      if(boundary!==null){
        evidence.phase='restore_observe';
        await sleep(4000);
        verifyStreams();
        evidence.restore_expected_pairs=restoreExpected.size;
        evidence.restore_received_frames=events.length-boundary;
        evidence.restore_received_pairs=reconcileRestoration(events,boundary,expected,starts,restoreExpected,restoreStarts).received_pairs;
      }
    }finally{
      clearInterval(timer);
      const closed=await Promise.allSettled(subs.map(sub=>sub.close()));
      evidence.stream_failures=subs.filter(s=>s.failure).map(s=>s.name);
      evidence.closed_subscribers=closed.filter(x=>x.status==='fulfilled').length;
      check(closed.every(x=>x.status==='fulfilled'),'socket close failed');
      if(boundary!==null){
        verifyStreams();
        // Also reject any late frame received during close.
        reconcileRestoration(events,boundary,expected,starts,restoreExpected,restoreStarts);
      }
    }
  }
  check(evidence.restored_posts===2&&evidence.acknowledged_mutations===4,'incomplete mutations');
  evidence.status='DIAGNOSTIC_PASS';evidence.phase='complete';
}
if(import.meta.url===pathToFileURL(process.argv[1]||'').href){
  const evidence={kind:'SUPABASE_REALTIME_DIAGNOSTIC',status:'INCOMPLETE',ranked_ready:false,node:process.versions.node,phase:'input',acknowledged_mutations:0,restored_posts:0};
  try{
    let raw='';for await(const chunk of process.stdin){raw+=chunk;check(raw.length<=65536,'input too large');}
    await run(JSON.parse(raw),evidence);
  }catch{evidence.failure='diagnostic failed at '+evidence.phase;}
  console.log(JSON.stringify(evidence));
  process.exit(evidence.status==='DIAGNOSTIC_PASS'?0:2);
}
