# Bounded quick diagnostic campaign

Run on one already provisioned disposable local stack with a verified canonical fixture and ordinary-user credentials (see AUTH_REPORT.md). The default is read-only; writes are an explicit opt-in, restricted to Ruxbase and Supabase with verified owner-update rules.

```sh
timeout 310s python3 campaign.py --platform ruxbase --origin http://127.0.0.1:18090 --dataset datasets/generated --out /private/quick-diagnostic --allow-mutations --include-auth --confirm-disposable
```

The runner executes read, ordered query, optional mixed update and optional password-login stages with a 300-second total deadline and bounded per-stage subprocess groups. Read/query/mixed use 10 RPS for 10 seconds, one repetition each. No long load or platform setup. A timeout terminates the process group; a failed or interrupted mutation requires discarding the disposable fixture before more measurements. Stop on the first failed stage; record missing stages explicitly. Requested unsupported features yield PARTIAL, not PASS. All stage receipts and JSON/CSV summaries are saved to a new private directory. A successful diagnostic does not certify the platform, deployment or competitive campaign. Appwrite/TrailBase currently support read/query only. Realtime/storage/complete CRUD and resource integration are not included in this runner. Linux POSIX host required; use the external timeout for an absolute wall guard.
