// Diagnostic only, not a competitive workload: the merged point-read workload
// with preallocated VUs overridden and each request tagged with its iteration.
import exec from 'k6/execution';
import { Trend } from 'k6/metrics';

const base = require(__ENV.DIAG_BASE_SCRIPT);
const preallocated = Number(__ENV.DIAG_PREALLOCATED_VUS);
if (preallocated !== 10 && preallocated !== 100) {
  throw new Error('preallocated VUs must be 10 or 100');
}
const scenario = base.options.scenarios.point_read;
export const options = { ...base.options,
  scenarios: { point_read: { ...scenario, preAllocatedVUs: preallocated } } };
const started = new Trend('diag_iteration_start_ms');
export const setup = base.setup;
export const teardown = base.teardown;
export const handleSummary = base.handleSummary;
export default function (data) {
  exec.vu.metrics.tags.i = String(exec.scenario.iterationInTest);
  started.add(Date.now(), { vu: String(exec.vu.idInTest) });
  base.default(data);
  delete exec.vu.metrics.tags.i;
}
