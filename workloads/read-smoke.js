import http from 'k6/http';
import { Counter, Trend } from 'k6/metrics';

const fixture = JSON.parse(__ENV.BENCH_FIXTURE_JSON);
const valid = new Counter('valid_reads');
const invalid = new Counter('invalid_reads');
const latency = new Trend('valid_read_latency', true);
const headers = {};
for (const [key, spec] of Object.entries(fixture.headers)) {
  headers[key] = spec.prefix + __ENV[spec.env];
}
export const options = {
  scenarios: { read: { executor: 'constant-arrival-rate', rate: 10, timeUnit: '1s', duration: '15s', preAllocatedVUs: 10, maxVUs: 30, gracefulStop: '5s' } },
  maxRedirects: 0,
  thresholds: { valid_reads: ['count==150'], invalid_reads: ['count==0'], dropped_iterations: ['count==0'] },
  summaryTrendStats: ['count', 'avg', 'p(50)', 'p(95)', 'p(99)'],
};
export default function () {
  const response = http.get(fixture.origin.replace(/\/$/, '') + fixture.path, { headers, redirects: 0, timeout: '3s', tags: { name: 'record_read_smoke' } });
  let ok = false;
  if (response.status === 200) {
    try {
      let value = response.json();
      for (const part of fixture.expected_path) {
        if (value === null || typeof value !== 'object' || !Object.prototype.hasOwnProperty.call(value, part)) throw new Error('missing key');
        value = value[part];
      }
      ok = value === fixture.expected_id;
    } catch (_) { ok = false; }
  }
  valid.add(ok ? 1 : 0);
  invalid.add(ok ? 0 : 1);
  if (ok) latency.add(response.timings.duration);
}
export function handleSummary(data) {
  const count = (name) => data.metrics[name]?.values?.count ?? null;
  return { [__ENV.BENCH_SUMMARY_PATH]: JSON.stringify({ valid_reads: count('valid_reads'), invalid_reads: count('invalid_reads'), dropped_iterations: count('dropped_iterations') ?? 0, valid_read_latency_ms: data.metrics.valid_read_latency?.values ?? null }, null, 2) };
}
