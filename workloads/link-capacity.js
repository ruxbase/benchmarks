import http from 'k6/http';
import { Counter, Trend } from 'k6/metrics';
const rate=Number(__ENV.BENCH_LINK_RATE);
const valid=new Counter('link_valid');
const invalid=new Counter('link_invalid');
const latency=new Trend('link_latency',true);
const expected='r'.repeat(1024);
export const options={
  scenarios:{link:{executor:'constant-arrival-rate',rate,timeUnit:'1s',duration:'10s',
    preAllocatedVUs:Math.max(20,Math.ceil(rate/10)),maxVUs:1000,gracefulStop:'3s'}},
  maxRedirects:0,summaryTrendStats:['count','p(50)','p(95)','p(99)'],
  thresholds:{link_invalid:['count==0'],dropped_iterations:['count==0']}
};
export default function(){
  const r=http.get(__ENV.BENCH_LINK_ORIGIN+'/probe',
    {headers:{'X-Bench-Link':__ENV.BENCH_LINK_KEY},redirects:0,timeout:'2s',tags:{name:'synthetic_link'}});
  const ok=r.status===200 && r.body===expected;
  valid.add(ok?1:0); invalid.add(ok?0:1);
  if(ok) latency.add(r.timings.duration);
}
export function handleSummary(data){
  const count=n=>data.metrics[n]?.values?.count??0;
  return {[__ENV.BENCH_LINK_SUMMARY]:JSON.stringify({valid:count('link_valid'),invalid:count('link_invalid'),
    dropped:count('dropped_iterations'),iterations:count('iterations'),requests:count('http_reqs'),
    latency:data.metrics.link_latency?.values??null})};
}
