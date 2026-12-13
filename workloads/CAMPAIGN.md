# Bounded quick diagnostic campaign

Run on one already provisioned disposable local stack with a verified canonical fixture and ordinary-user credentials (see AUTH_REPORT.md). The default is read-only; writes are an explicit opt-in, restricted to Ruxbase and Supabase with verified owner-update rules.

```sh
timeout 310s python3 campaign.py --platform ruxbase --origin http://127.0.0.1:18090 --dataset datasets/generated --out /private/quick-diagnostic --allow-mutations --include-auth --confirm-disposable
```

The runner executes read, ordered query, optional mixed update and optional password-login stages with a 300-second total deadline and bounded per-stage subprocess groups. Read/query/mixed use 10 RPS for 10 seconds, one repetition each. No long load or platform setup. A timeout terminates the process group; a failed or interrupted mutation requires discarding the disposable fixture before more measurements. Stop on the first failed stage; record missing stages explicitly. Requested unsupported features yield PARTIAL, not PASS. All stage receipts and JSON/CSV summaries are saved to a new private directory. A successful diagnostic does not certify the platform, deployment or competitive campaign. Appwrite/TrailBase support read/query and optional one-shot auth; mixed updates remain unsupported. Realtime/storage/complete CRUD are not included in this runner. Linux POSIX host required; use the external timeout for an absolute wall guard.

## Optional aligned resource telemetry

Append `--resource-project rbbench-local --resource-services app,postgres` to a disposable Linux Docker campaign. The supplied inventory must cover the entire running project, with one running container per service, and the requested API port must be uniquely bound to loopback by that project. The sampler checks identity and membership before and after each timed read/query/mixed stage. It records raw Docker samples and selects only samples whose full collection interval is inside the k6 nominal arrival window. At least two in-window samples are required; incomplete/invalid capture fails the stage. Auth is one-shot and explicitly not sampled. Sample means and extrema are not continuous utilization or true peak memory. Reports retain raw SHA-256 and window, with no ranking. Setup is within the existing stage and 300-second campaign budgets; no remote generator support or full topology admission yet. CI uses real k6 and a Docker-hosted protocol double, not a BaaS. The CI-only Python image tag is not a competitive runtime pin.
