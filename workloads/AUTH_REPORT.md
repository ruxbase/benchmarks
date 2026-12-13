# Authentication and diagnostic report

Password-login probe (one login, not a load campaign) for Ruxbase/Supabase only. Set BENCH_USER_EMAIL and BENCH_USER_PASSWORD in a private shell, plus BENCH_SUPABASE_ANON_KEY for Supabase. The canonical email must match the selected tenant/user. Do not use service-role or administrative credentials. Example:

```sh
timeout 45s python3 auth_probe.py --platform ruxbase --origin http://127.0.0.1:18090 --dataset datasets/generated --confirm-disposable
```

The probe measures the login and a subsequent authorized read, checks foreign and anonymous denial, and never saves the returned token. Supabase revokes the newly created local refresh session (existing access token remains valid until expiry); Ruxbase stateless token is discarded. Appwrite/TrailBase password-login/session lifecycle adapters and comparative authentication load remain pending. Run only on disposable hosts. CI unit tests use synthetic protocol responses.

Aggregate explicit read/query/mixed receipts into JSON and CSV:

```sh
python3 report.py --receipt results/read-diagnostic-EXAMPLE/receipt.json --receipt results/query-diagnostic-EXAMPLE/receipt.json --out /private/diagnostic-report
```

Receipts are deduplicated by SHA-256, raw iteration accounting is revalidated, failures/timeouts and unrun trials remain explicit, and medians/ranges are emitted only for groups whose trials all passed. Configurations (platform, mode, fixture, tenant, rate, duration, write mix, SLO) are not pooled. This is a diagnostic report only, not an admission certificate; it has no rankings. Resource/pgbench/auth/realtime/storage aggregation and actual campaign-wide evidence remain pending.
