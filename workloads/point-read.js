import http from 'k6/http';
import { fail } from 'k6';
import exec from 'k6/execution';
import { SharedArray } from 'k6/data';
import { Counter, Trend, Gauge } from 'k6/metrics';
import {finiteArrival,ARRIVAL_SCHEDULER} from './arrival-schedule.js';

const plan = JSON.parse(open(__ENV.BENCH_READ_PLAN));
const records = new SharedArray('canonical tenant posts', () => plan.records);
const mode = plan.mode || 'read';
const queries = new SharedArray('canonical queries', () => plan.queries || []);
const reads = new SharedArray('mixed reads', () => plan.reads || []);
const writes = new SharedArray('mixed writes', () => plan.writes || []);
const writeAttempts = new Counter('write_attempts');
const validWrites = new Counter('valid_writes');
const persistedWrites = new Counter('persisted_writes');
const restoredWrites = new Counter('restored_writes');
const restoreFailures = new Counter('restore_failures');
const valid = new Counter('valid_records');
const invalid = new Counter('invalid_records');
// Disjoint sanitized failure buckets. Never log response bodies, headers or URLs.
const failures = Object.fromEntries(['semantic_mismatch','transport_timeout','transport_other',
  'http_429','http_5xx','http_other'].map(k=>[k,new Counter('failure_'+k)]));
const within = new Counter('within_slo');
const scenarioStart = new Gauge('scenario_start_ms');
const latency = new Trend('valid_latency', true);
const privatePostChecks = new Counter('private_post_checks');
const base = {};
if (plan.platform === 'supabase') base.apikey = __ENV.BENCH_SUPABASE_ANON_KEY;
if (plan.platform === 'appwrite') base['X-Appwrite-Project'] = __ENV.BENCH_APPWRITE_PROJECT;
const authenticated = {...base};
if (plan.platform === 'appwrite') authenticated['X-Appwrite-JWT'] = __ENV.BENCH_USER_TOKEN;
else authenticated.Authorization = (plan.platform === 'ruxbase' ? '' : 'Bearer ') + __ENV.BENCH_USER_TOKEN;
const anonymous = {...base};
if (plan.platform === 'supabase') anonymous.Authorization = 'Bearer ' + __ENV.BENCH_SUPABASE_ANON_KEY;

export const options = {
  scenarios: { point_read: finiteArrival(plan.rate,plan.seconds,Math.min(1000,Math.max(10,Math.ceil(plan.rate/10))),1000) },
  setupTimeout: '25s', teardownTimeout: '30s',
  maxRedirects: 0,
  summaryTrendStats: ['count','p(50)','p(95)','p(99)'],
  thresholds: { invalid_records:['count==0'], dropped_iterations:['count==0'] },
};

function get(item, headers) {
  return http.get(plan.origin + item.path,{headers,redirects:0,timeout:'3s',tags:{name:'point_read'}});
}
function normalizeRow(row) {
  if (!row || typeof row !== 'object' || Array.isArray(row)) return null;
  if (plan.platform === 'appwrite') return {...row,id:row.$id};
  if (plan.platform === 'trailbase') {
    if (typeof row.logical_id !== 'string' || !/^p[0-9a-f]{14}$/.test(row.logical_id) ||
        !Number.isSafeInteger(row.id) || row.id!==parseInt(row.logical_id.slice(1),16)+1) return null;
    if (row.published !== 0 && row.published !== 1 && typeof row.published !== 'boolean') return null;
    return {...row,id:row.logical_id,published:row.published===1||row.published===true};
  }
  return row;
}
function normalized(response) {
  if (response.status !== 200) return null;
  try {
    let row = response.json();
    if (plan.platform === 'supabase') {
      if (!Array.isArray(row) || row.length !== 1) return null;
      row = row[0];
    }
    return normalizeRow(row);
  } catch (_) { return null; }
}
function matchesRow(row, expected) {
  return row !== null && Object.keys(expected).every(k => Object.prototype.hasOwnProperty.call(row,k) && row[k]===expected[k]);
}
function matches(response, expected) {
  return matchesRow(normalized(response), expected);
}
function matchesQuery(response, expected) {
  if (response.status !== 200) return false;
  try {
    const body=response.json();
    const rows=plan.platform==='supabase'?body:plan.platform==='ruxbase'?body.items:plan.platform==='appwrite'?body.rows:body.records;
    return Array.isArray(rows)&&rows.length===expected.length&&rows.every((r,i)=>matchesRow(normalizeRow(r),expected[i]));
  } catch (_) { return false; }
}
function patch(item, title) {
  const headers={...authenticated,'Content-Type':'application/json'};
  if(plan.platform==='supabase') headers.Prefer='return=representation';
  return http.patch(plan.origin+item.path,JSON.stringify({title}),{headers,redirects:0,timeout:'3s',tags:{name:'owner_update'}});
}
function updateAcknowledged(response, expected) {
  // TrailBase's native PATCH returns HTTP 200 and no representation.
  // This is only provisional acknowledgement until teardown independently reads
  // the exact updated row. Do not claim a full-record response or rank latency.
  if (plan.platform === 'trailbase') return response.status===200 && response.body==='';
  return matches(response,expected);
}
function denied(response) {
  if ([401,403,404].includes(response.status)) return true;
  if (plan.platform === 'supabase' && response.status===200) {
    try { const body=response.json(); return Array.isArray(body)&&body.length===0; } catch (_) {}
  }
  return false;
}
export function setup() {
  if (!matches(get(records[0],authenticated),records[0].expected)) fail('ordinary-user positive probe failed');
  if (!denied(get(plan.foreign,authenticated))) fail('cross-tenant denial probe failed');
  if (!denied(get(records[0],anonymous))) fail('anonymous denial probe failed');
  if(mode==='query') {
    for(const q of queries) if(!matchesQuery(get(q,authenticated),q.expected)) fail('ordered query preflight failed');
  }
  if(mode==='mixed') {
    for(const w of writes) if(!matches(get(w,authenticated),w.expected)) fail('mixed baseline mismatch');
  }
}
export default function () {
  scenarioStart.add(exec.scenario.startTime);
  const i=exec.scenario.iterationInTest;
  let response,ok;
  if(mode==='query') {
    const q=queries[i%queries.length];
    response=get(q,authenticated);
    ok=matchesQuery(response,q.expected);
  } else if(mode==='mixed' && Math.floor((i+1)*plan.write_percent/100)>Math.floor(i*plan.write_percent/100)) {
    const w=writes[Math.floor((i+1)*plan.write_percent/100)-1];
    writeAttempts.add(1);
    if(!w) fail('unexpected write index');
    response=patch(w,w.updated.title);
    ok=updateAcknowledged(response,w.updated);
    validWrites.add(ok?1:0);
  } else {
    const pool=mode==='mixed'?reads:records;
    const item=pool[i%pool.length];
    response=get(item,authenticated);
    ok=matches(response,item.expected);
  }
  valid.add(ok?1:0);
  invalid.add(ok?0:1);
  if(!ok) {
    const status=response.status;
    const kind=status===200?'semantic_mismatch':
      status===0?(response.error_code===1050?'transport_timeout':'transport_other'):
      status===429?'http_429':status>=500&&status<=599?'http_5xx':'http_other';
    failures[kind].add(1);
  }
  within.add(ok&&response.timings.duration<=plan.slo_ms?1:0);
  if(ok) latency.add(response.timings.duration);
}
function privatePostAuthorization() {
  if(plan.private_remote===true) {
    if (!matches(get(records[0],authenticated),records[0].expected)) fail('private post positive probe failed');
    privatePostChecks.add(1);
    if (!denied(get(plan.foreign,authenticated))) fail('private post foreign probe failed');
    privatePostChecks.add(1);
    if (!denied(get(records[0],anonymous))) fail('private post anonymous probe failed');
    privatePostChecks.add(1);
  }
}
export function teardown() {
  if(mode!=='mixed') { privatePostAuthorization(); return; }
  let persisted=0,restored=0,failures=0;
  for(const w of writes) {
    const result=get(w,authenticated);
    if(matches(result,w.updated)) {
      persisted++;
      if(updateAcknowledged(patch(w,w.expected.title),w.expected)&&matches(get(w,authenticated),w.expected)) restored++;
      else failures++;
    } else if(!matches(result,w.expected)) failures++;
  }
  if (!denied(get(plan.foreign,authenticated)) || !denied(get(records[0],anonymous))) failures++;
  persistedWrites.add(persisted);
  restoredWrites.add(restored);
  restoreFailures.add(failures);
  if(failures) fail('mixed restoration or persistence verification failed');
  privatePostAuthorization();
}
export function handleSummary(data) {
  const count = name => data.metrics[name]?.values?.count ?? 0;
  return { [__ENV.BENCH_SUMMARY_PATH]: JSON.stringify({
    arrival_scheduler:ARRIVAL_SCHEDULER,
    scenario_start_ms:data.metrics.scenario_start_ms?.values?.value ?? null,
    valid:count('valid_records'),invalid:count('invalid_records'),dropped:count('dropped_iterations'),
    within_slo:count('within_slo'),iterations:count('iterations'),
    failure_counts:Object.fromEntries(Object.keys(failures).map(k=>[k,count('failure_'+k)])),
    ...(mode==='mixed'?{write_attempts:count('write_attempts'),valid_writes:count('valid_writes'),persisted_writes:count('persisted_writes'),restored_writes:count('restored_writes'),restore_failures:count('restore_failures')}:{}),
    ...(plan.private_remote===true?{private_post_checks:count('private_post_checks')}:{}),
    latency_ms:data.metrics.valid_latency?.values ?? null
  },null,2) };
}
