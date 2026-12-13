# Authentication and diagnostic report

Password-login probe (one login, not a load campaign) for all four BaaS platforms. Set BENCH_USER_EMAIL and BENCH_USER_PASSWORD in a private shell, plus BENCH_SUPABASE_ANON_KEY for Supabase or BENCH_APPWRITE_PROJECT for Appwrite (disposable rbbench- project ID). The canonical email must match the selected tenant/user. Do not use service-role or administrative credentials. Example:

```sh
timeout 45s python3 auth_probe.py --platform ruxbase --origin http://127.0.0.1:18090 --dataset datasets/generated --confirm-disposable
```

The probe measures the login and a subsequent authorized read, checks foreign and anonymous denial, and never saves the returned token. Supabase revokes the newly created local refresh session (existing access token remains valid until expiry); Ruxbase stateless token is discarded. Appwrite creates an ordinary password session, confirms account identity, obtains a JWT, and deletes only that session. TrailBase correlates the returned claims with the synthetic identity, relies on the real API to verify the token, and uses POST logout to revoke only its refresh token when issued. Login request latency and Appwrite/TrailBase token-ready elapsed time are separate; these are not comparable sustained authentication scores. The shared probe is exercised by the live Appwrite and TrailBase CI diagnostics in this candidate. Comparative authentication load remains pending. Run only on disposable hosts. CI unit tests use synthetic protocol responses.

Aggregate explicit read/query/mixed receipts into JSON and CSV:

```sh
python3 report.py --receipt results/read-diagnostic-EXAMPLE/receipt.json --receipt results/query-diagnostic-EXAMPLE/receipt.json --out /private/diagnostic-report
```

Receipts are deduplicated by SHA-256, raw iteration accounting is revalidated, failures/timeouts and unrun trials remain explicit, and medians/ranges are emitted only for groups whose trials all passed. Configurations (platform, mode, fixture, tenant, rate, duration, write mix, SLO) are not pooled. This is a diagnostic report only, not an admission certificate; it has no rankings. Resource/pgbench/auth/realtime/storage aggregation and actual campaign-wide evidence remain pending.

## Bounded common authentication concurrency candidate

All four live CI jobs call auth_load.run on eight distinct ordinary synthetic users (owner 0 of tenants 0–7), two fixed waves of four workers with a start barrier. No adaptive retries, no rate-limit changes, no admin credentials, no secret emission. Each workflow checks login, identity, native token readiness, authorized exact read, cross-tenant and anonymous denial, and existing platform-specific session cleanup. Supabase CI uses explicit split loopback Auth/REST origins; gateway path remains the default one-shot contract. Login, token-ready, read and full workflow times reported separately, only aggregate successful complete 8/8 batches; failure and NOT_RUN slots retained, fail-stop between waves. 90-second admission/accounting cap with bounded per-request timeouts and existing outer CI timeouts; not a hard interruption of an in-flight cleanup. This is fixed concurrency, not offered arrival-rate or sustainable throughput. Auth cleanup semantics differ; stateless access tokens discarded, no revocation claim. No ranked result, no competitive cap changes. Actual CI pending.
