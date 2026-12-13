import http from 'k6/http';
import { fail } from 'k6';
import exec from 'k6/execution';
import { SharedArray } from 'k6/data';
import { Counter, Trend } from 'k6/metrics';

const plan = JSON.parse(open(__ENV.BENCH_READ_PLAN));
const records = new SharedArray('canonical tenant posts', () => plan.records);
const valid = new Counter('valid_records');
const invalid = new Counter('invalid_records');
const within = new Counter('within_slo');
const latency = new Trend('valid_latency', true);
const base = {};
if (plan.platform === 'supabase') base.apikey = __ENV.BENCH_SUPABASE_ANON_KEY;
if (plan.platform === 'appwrite') base['X-Appwrite-Project'] = __ENV.BENCH_APPWRITE_PROJECT;
const authenticated = {...base};
if (plan.platform === 'appwrite') authenticated['X-Appwrite-JWT'] = __ENV.BENCH_USER_TOKEN;
else authenticated.Authorization = (plan.platform === 'ruxbase' ? '' : 'Bearer ') + __ENV.BENCH_USER_TOKEN;
const anonymous = {...base};
if (plan.platform === 'supabase') anonymous.Authorization = 'Bearer ' + __ENV.BENCH_SUPABASE_ANON_KEY;

export const options = {
  scenarios: { point_read: { executor: 'constant-arrival-rate', rate: plan.rate, timeUnit: '1s', duration: plan.seconds + 's', preAllocatedVUs: Math.min(1000,Math.max(10,Math.ceil(plan.rate/10))), maxVUs: 1000, gracefulStop: '5s' } },
  maxRedirects: 0,
  summaryTrendStats: ['count','p(50)','p(95)','p(99)'],
  thresholds: { invalid_records:['count==0'], dropped_iterations:['count==0'] },
};

function get(item, headers) {
  return http.get(plan.origin + item.path,{headers,redirects:0,timeout:'3s',tags:{name:'point_read'}});
}
function normalized(response) {
  if (response.status !== 200) return null;
  try {
    let row = response.json();
    if (plan.platform === 'supabase') {
      if (!Array.isArray(row) || row.length !== 1) return null;
      row = row[0];
    }
    if (!row || typeof row !== 'object' || Array.isArray(row)) return null;
    if (plan.platform === 'appwrite') return {...row,id:row.$id};
    if (plan.platform === 'trailbase') {
      if (row.published !== 0 && row.published !== 1 && typeof row.published !== 'boolean') return null;
      return {...row,id:row.logical_id,published:row.published===1||row.published===true};
    }
    return row;
  } catch (_) { return null; }
}
function matches(response, expected) {
  const row = normalized(response);
  return row !== null && Object.keys(expected).every(k => Object.prototype.hasOwnProperty.call(row,k) && row[k]===expected[k]);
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
}
export default function () {
  const item=records[exec.scenario.iterationInTest % records.length];
  const response=get(item,authenticated);
  const ok=matches(response,item.expected);
  valid.add(ok?1:0);
  invalid.add(ok?0:1);
  within.add(ok&&response.timings.duration<=plan.slo_ms?1:0);
  if(ok) latency.add(response.timings.duration);
}
export function handleSummary(data) {
  const count = name => data.metrics[name]?.values?.count ?? 0;
  return { [__ENV.BENCH_SUMMARY_PATH]: JSON.stringify({
    valid:count('valid_records'),invalid:count('invalid_records'),dropped:count('dropped_iterations'),
    within_slo:count('within_slo'),iterations:count('iterations'),latency_ms:data.metrics.valid_latency?.values ?? null
  },null,2) };
}
