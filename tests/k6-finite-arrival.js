import {sleep} from 'k6';
import {finiteArrival,ARRIVAL_SCHEDULER} from '../workloads/arrival-schedule.js';
const overloaded=__ENV.BENCH_SCHEDULER_OVERLOAD==='true';
const rate=overloaded?500:10;
export const options={scenarios:{probe:finiteArrival(rate,10,overloaded?1:10,overloaded?1:10)}};
export default function () { if(overloaded) sleep(0.1); }
export function handleSummary(data) {
  const count=name=>data.metrics[name]?.values?.count??0;
  return {[__ENV.BENCH_SCHEDULER_OUT]:JSON.stringify({arrival_scheduler:ARRIVAL_SCHEDULER,
    rate,seconds:10,iterations:count('iterations'),dropped:count('dropped_iterations')})};
}
