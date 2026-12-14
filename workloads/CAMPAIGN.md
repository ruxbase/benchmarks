# Bounded quick diagnostic campaign

Run on one already provisioned disposable local stack with a verified canonical fixture and ordinary-user credentials (see AUTH_REPORT.md). The default is read-only; writes are an explicit opt-in, restricted to Ruxbase, Supabase and TrailBase with verified owner-update rules.

```sh
timeout 310s python3 campaign.py --platform ruxbase --origin http://127.0.0.1:18090 --dataset datasets/generated --out /private/quick-diagnostic --allow-mutations --include-auth --confirm-disposable
```

The runner executes read, ordered query, optional mixed update and optional password-login stages with a 300-second total deadline and bounded per-stage subprocess groups. Read/query/mixed use 10 RPS for 10 seconds, one repetition each. No long load or platform setup. A timeout terminates the process group; a failed or interrupted mutation requires discarding the disposable fixture before more measurements. Stop on the first failed stage; record missing stages explicitly. Requested unsupported features yield PARTIAL, not PASS. All stage receipts and JSON/CSV summaries are saved to a new private directory. A successful diagnostic does not certify the platform, deployment or competitive campaign. Appwrite supports read/query and optional one-shot auth; mixed updates remain unsupported. TrailBase supports bounded mixed with explicit empty-ack/readback semantics, not comparable full-record response latency. Realtime/storage/complete CRUD are not included in this runner. Linux POSIX host required; use the external timeout for an absolute wall guard.

## Optional aligned resource telemetry

Append `--resource-project rbbench-local --resource-services app,postgres` to a disposable Linux Docker campaign. The supplied inventory must cover the entire running project, with one running container per service, and the requested API port must be uniquely bound to loopback by that project. The sampler checks identity and membership before and after each timed read/query/mixed stage. It records raw Docker samples and selects only samples whose full collection interval is inside the k6 nominal arrival window. At least two in-window samples are required; incomplete/invalid capture fails the stage. Auth is one-shot and explicitly not sampled. Sample means and extrema are not continuous utilization or true peak memory. Reports retain raw SHA-256 and window, with no ranking. Setup is within the existing stage and 300-second campaign budgets; no remote generator support or full topology admission yet. CI uses real k6 and a Docker-hosted protocol double, not a BaaS. The CI-only Python image tag is not a competitive runtime pin.

## Bounded arrival-rate ladder (B07 diagnostic)

`python3 stress.py --platform ruxbase --origin http://127.0.0.1:18090 --dataset datasets/generated --out /private/read-ladder --confirm-disposable`

Fixed read-only 10, 100, 500 RPS steps, 10 seconds each, 50-second per-step subprocess deadline, 180-second total deadline (inside B07's four-minute budget). Same verified fixture and ordinary user; read_bench preflight at each step. Revalidate report, raw counters and plan hash; stop at first semantic/HTTP failure, timeout, invalid evidence, dropped offers or p95 above 20 ms. Dropped offers/SLO exceedance are LIMIT_OBSERVED, not an engine failure or proven saturation; failures/timeouts remain INCOMPLETE. Record NOT_RUN explicitly. Highest passing tested rate is not a sustained rate; no extrapolation or ranking, no resource/generator admission. CI runs real k6 against the existing protocol double only; actual stacks and three-repeat competitive design remain pending.

## Unified Phase 02 hosted diagnostic campaign

Run the **Unified phase 02 diagnostic evidence** workflow (workflow_dispatch or changes to the unified workflow/validator). It invokes the four existing live workflows plus the aligned resource protocol-double workflow as reusable jobs; these use isolated hosted runners, not shared competitive SUT hardware. Each exports only an allowlisted scenario summary and source receipt hashes, never credentials or private fixture files. The final job checks same run ID, attempt, revision, successful jobs and explicit stage coverage; missing/failed/stale evidence fails consolidation. Download phase02-consolidated for report.json and coverage.csv. B01/B02 Appwrite NOT_EQUIVALENT is explicit, B07 failed high-rate steps retained, B06 engine-only with native resource coverage not measured. The report is diagnostic evidence coverage, not competitive qualification or owner approval. Existing local quick runner and 120-minute competitive cap unchanged.

The coverage CSV records scenario state separately from envelope admission (ACCEPTED/PARTIAL/REJECTED). A same-run successful producer with one incomplete scenario preserves other observed stage states as PARTIAL; stale, failed or missing envelopes are rejected and do not contribute stage claims. CRUD rounds are flat DIAGNOSTIC_PASS lifecycle receipts; other repeated drivers use PASS wrapper rounds. All existing correctness thresholds remain unchanged.

## Phase 04D.1 — competitive plan compiler (execution disabled)

```sh
python3 competitive_plan.py --out /private/competitive-plan.json
```

Exact all-four order, optional --order comma-separated permutation. 32 rows (eight scenario dispositions per platform), 1320s per stack, 5280s workload reservation, 1920s overhead, hard 7200s measurement cap. B06 is concurrent, zero additive time. Appwrite B01/B02/B05 NOT_EQUIVALENT, no reassignment of excluded budgets; preserve TrailBase empty-ACK, Ruxbase same-user SSE and distinct storage cohorts. Timed CRUD and independent storage acceptance explicitly blocked; other stages NOT_RUN and review required. No rate schedule is frozen by this compiler. No child processes, credentials or network. This is the contract for the next runner implementation, not an execution engine. Existing quick runner unchanged. E01–E06 and actual two-host evidence remain HOLD.

## Phase 04D.2 — execution-control rehearsal (no live adapter)

```sh
timeout 70s python3 competitive_runner.py --rehearse --out /private/campaign-rehearsal
```

The compiler is revalidated and expanded into 32 stage dispositions with 64 uniquely named synthetic control slots: B02/B03 three 100-RPS slots per eligible platform, B07 three repeats at each of 100/500/1000 RPS, B04/B05 one workflow slot each. Rates and 10-second nominal durations are PROPOSED_NOT_APPROVED labels only, not actual offers or a final schedule. B01, B08 and B06 remain blocked/not executed, Appwrite exclusions preserved. Actual stage state remains NOT_RUN or NOT_EQUIVALENT; rehearsal states are distinct. Each slot has its own bounded process-group deadline, with stage and global deadline minima, one-second termination reserve, stop-on-first-failure, retained partial/raw evidence and atomic campaign journal. No untrusted command arguments, network destination or credential input; fixed worker emits only a synthetic control receipt. No real platform switching, setup, live adapters, resource measurements or ranking. Rehearsal capped at 60s, external guard 70s; OS scheduling/kill/journal overhead is not a hard realtime guarantee. Competitive measurement reservation remains 7200s; no reuse of excluded budgets. Live execution remains DISABLED and E01–E06 HOLD. Full native workload adapter integration, timed CRUD, independent storage verification, exact rate/SLO approval and two-host admission remain open. Existing quick runner unchanged.

## Phase 04D.2b — one private native diagnostic adapter

Use campaign_trial.py run on an explicitly admitted disposable generator, with the same host/link/dataset/credential arguments documented for remote_transport.py and remote_features.py. Start the SUT capture separately (60s HTTP, 120s features), with the exact same unique trial ID and same live host/link session. Example:

```sh
python3 campaign_trial.py run --platform ruxbase --mode read --local GENERATOR_PRIVATE_IP --peer SUT_PRIVATE_IP --port 18090 --sut /private/sut.json --generator /private/generator.json --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json --key-file /private/link.key --dataset /private/medium --trial-id TRIAL_ID --out /private/trial
```

Append both --confirm-disposable and --confirm-trusted-private-network; for mixed/realtime/storage-lifecycle explicitly add --allow-mutations; for auth/realtime/storage-lifecycle provide --credentials private JSON. Ordinary read credentials retain documented BENCH_* environment names. No supplied command, proxy, setup key or competitive rate option. Existing HTTP contract remains 10 RPS / 10s / one trial. Fixed process group time limits 90–120s including preflight and post-route verification; external timeout remains recommended. Output new private directory, campaign.json and original raw artifacts; a successful exit means workload observed, not admitted. Mutation timeout/failure preserves discard gate.

```sh
python3 campaign_trial.py reconcile --trial-dir /private/trial --capture /private/sut-capture.json --clock-offset-ms OBSERVED_OFFSET --clock-uncertainty-ms OBSERVED_BOUND --confirm-clock-bound --out /private/reconciled.json
```

Mutating modes require --post-scan /private/native-export (all five canonical JSONL tables, independently collected after the trial); storage-lifecycle additionally requires --storage-witness /private/storage-export.json. Recompute raw k6 summary and exact plan hash or feature resource alignment; verify workload/journal/host/link/trial identity, then check full scan content and storage witness. Keep raw artifacts private. A content match is not authenticated provenance, restoration authorization, continuous envelope enforcement, or B08 acceptance. No live capture adapter, automatic stack activation, cross-platform runner or competitive rate schedule activated; E01–E06 remain HOLD. Existing 64-slot synthetic rehearsal remains unchanged. 120-minute competitive measurement cap unchanged.

## Phase 04D.3 — sequential operator diagnostic handoffs

On the admitted generator, with a clean checkout and a single campaign nonce used for refreshed host preflights, run:

```sh
python3 campaign_orchestrator.py init --session /private/diagnostic-session --nonce CAMPAIGN_NONCE --confirm-disposable
python3 campaign_orchestrator.py reserve --session /private/diagnostic-session --confirm-disposable
```

The reservation prints one platform/mode/trial ID. Operator activates exactly that disposable stack, verifies independent fixture/restoration, starts SUT capture and runs campaign_trial.py with the exact reserved ID. Use fresh host/link evidence as needed, same campaign nonce and OS identities. Record with:

```sh
python3 campaign_orchestrator.py record --session /private/diagnostic-session --trial-dir /private/trial --capture /private/sut-capture.json --sut /private/sut.json --generator /private/generator.json --clock-offset-ms OBSERVED_OFFSET --clock-uncertainty-ms OBSERVED_BOUND --confirm-clock-bound --confirm-disposable
```

Mutations require --post-scan and storage additionally --storage-witness. No next reservation until raw reconciliation completes; failed evidence stops the session. Use abort on any failed or interrupted workload. One controller lock, same checkout and boot, monotonic wall-time consistency, same host fingerprints and canonical fixture, distinct trial/journal hashes. Reconciliation artifacts kept privately. This is a diagnostic-only operator-controlled sequence (one per eligible mode, 22 slots), not the 64-slot proposed competitive repetition schedule. 2310s reserved diagnostic work +1920s overhead =4230s (70.5 min), all elapsed handoff time counted after init, including any setup done then; abort on cap/overhead breach, no excluded budget reuse. Time checks occur at CLI handoffs, not a continuous cross-host watchdog; existing child deadlines apply. No automated activation or guarantee only one stack is active, no authorization to reuse mutated fixtures, no independent evidence authentication. B01 timed CRUD and B08 independent native capture remain open, actual competitive states NOT_RUN/NOT_EQUIVALENT. E01–E06 HOLD, 7200s competitive cap unchanged.

### Phase 04D.4 — reservation-bound execution and first VPS handoff

After reserve and SUT sampler readiness, use campaign_orchestrator.py run --session /private/diagnostic-session with the same arguments as campaign_trial.py run. A new reservation must execute through this action; record checks the exact journal hash produced by that launch. The inherited absolute monotonic deadline is the earlier of reservation deadline and campaign deadline, with preflight included. No new launch after expiry or duplicate launch of the reserved ID; failure stops the diagnostic session. The controller lock is held through workload execution; no background cross-host watchdog is asserted. Remote SUT captures now check the exact local Docker inventory on each sample plus final verify, with a one-second command budget. Missing/extra containers or missing check counts invalidate capture; older capture receipts without counts are not accepted. This does not prove no unrelated native processes or continuous host exclusivity. See VPS_HANDOFF.md for the first real read-only diagnostic and explicit remaining blockers; no competitive schedule approved.
