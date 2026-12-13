# Shared point-read diagnostic

After loading the exact canonical fixture into a fresh disposable stack and obtaining a real ordinary-user credential for the specified tenant, use:

```sh
python3 read_bench.py --platform ruxbase --origin http://127.0.0.1:18090 --dataset datasets/generated --tenant 0 --rate 10 --seconds 10 --repeat 1 --confirm-disposable
```

Set BENCH_USER_TOKEN in the shell; Supabase additionally requires BENCH_SUPABASE_ANON_KEY (legacy anon key, never service-role), and Appwrite BENCH_APPWRITE_PROJECT plus an ordinary-user JWT. No admin key is accepted by the launcher; operator credential provenance still needs verification. Local loopback HTTP only, no redirects. Use a dedicated disposable host. The preflight requires a correct positive read and denial for both foreign-tenant and anonymous reads. A positive response must match every canonical post field; platform-specific envelope/ID normalization is explicit. TrailBase uses integer PK plus logical_id. Appwrite requires the bench database and bench_posts table.

Constant arrival rate 10/100/500/1000/2500/5000, 10–45 seconds, one to three repetitions. The process deadline is seconds+20 per trial, at most 195 seconds for the full diagnostic (plus input verification). Each trial reconciles completed iterations against valid/invalid counters and records both nominal and observed offers (k6 v2.4 may schedule one terminal tick when its timer and deadline are simultaneously ready; no missing offers or more than one extra are accepted), p50/p95/p99 and goodput at the provisional 20ms threshold. Setup requests are not included in custom latency/count metrics. Results are never ranked-ready; no resource telemetry, full platform readiness, equivalent mutations, mixed/query/auth/realtime/storage or competitive reporting yet. Real k6 CI uses a synthetic local protocol double and checksum-pinned k6 archive; it does not exercise any actual BaaS. Keep private results outside public reports until reviewed.
