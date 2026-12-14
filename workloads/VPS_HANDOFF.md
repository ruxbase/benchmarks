# Phase 04D.4 — owner handoff for bounded first live diagnostic

**HOLD for competitive execution.** This is a concrete operator handoff, not an engineering-freeze or qualification certificate. No privileged commands are executed by this document or the orchestrator. Do not use a production host, or a host still running another qualification campaign. Owner must designate two disposable Linux hosts; independent reviewer must review exact merged candidate, budgets and evidence. Existing 5 CPU / 6 GiB / zero-swap SUT proposal; minimum host limits in HOST_ADMISSION.md. Use exact clean merged checkout on both hosts, record full SHA and tree. No new engine code, no policy relaxation, no public listener or privileged token on generator.

## 1. First live trial (not the 22-slot campaign)

Begin with Ruxbase read only, one 10 RPS x 10s trial (100 nominal offers). Do not begin with mixed, a high-rate ladder or all four stacks. Before any workloads, confirm independent host ownership, no competing workload, private firewall and network protection, clock offset and uncertainty. Preserve private raw evidence outside checkout, mode 0700 directories/0600 files; never upload tokens, resolved models or raw native auth data.

* Follow HOST_ADMISSION.md for simultaneous idle 30s host preflights, same nonce, separate SUT and generator. Pair the two receipts.
* Follow LINK_ADMISSION.md for the synthetic capacity test, exact private IPv4 peers, ephemeral key, target and generator receipts, and pair. If any gate fails, preserve failure and stop; do not change thresholds.
* Follow VPS_RESOURCE_ADMISSION.md and RUNTIME_ADMISSION.md for reviewed complete stack and resource overlay, exact image/binary and source provenance. Only owner activates disposable stack; verify no other benchmark stack, no outside interference. For private API use only the explicitly reviewed SUT private IP binding restricted to generator; original hosted loopback examples are not remote deployment instructions. Verify actual route/firewall independently.
* Prepare the canonical medium seed 42, 100000 posts, 100000 comments, 200700 total rows. Use original native provisioning contracts and independent full persisted scan per PHASE04A_FIXTURE_ADMISSION.md. Preserve complete raw scan, runtime identity, auth mapping, ACL and index verification. CI seed evidence is not a substitute for actual SUT load. The idle preflight prohibits even stopped Docker containers; if provisioning/scan exceeds the 15-minute receipt freshness, stop and obtain a fresh admissible idle session (owner may review a volume-preserving teardown/recreation of only the disposable project, and verify persisted fixture after restart). Do not extend timestamps or reuse stale receipts. If the gate cannot be satisfied, record a tooling blocker rather than bypassing it.
* Independently verify clock bound (offset = SUT minus generator, abs <=1000ms; uncertainty 1–100ms). Actual measurement not supplied by scripts. Pick a fresh 32-hex trial ID on both hosts.

On SUT, use the exact prepared Ruxbase project and original/effective resolved model (private JSON):

```sh
timeout 300s python3 remote_resources.py capture --platform ruxbase --project PROJECT --original /private/original.json --effective /private/effective.json --sut /private/sut.json --generator /private/generator.json --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json --trial-id TRIAL_ID --out /private/sut-capture.json --confirm-disposable
```

Once the sampler prints ready, run on generator (ordinary BENCH_USER_TOKEN in environment, not shell history):

```sh
timeout 100s python3 campaign_trial.py run --platform ruxbase --mode read --local GENERATOR_PRIVATE_IP --peer SUT_PRIVATE_IP --port 18090 --sut /private/sut.json --generator /private/generator.json --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json --key-file /private/link.key --dataset /private/medium --trial-id TRIAL_ID --out /private/first-trial --confirm-disposable --confirm-trusted-private-network
```

After capture exits, transfer its raw receipt securely and reconcile:

```sh
python3 campaign_trial.py reconcile --trial-dir /private/first-trial --capture /private/sut-capture.json --clock-offset-ms OFFSET --clock-uncertainty-ms BOUND --confirm-clock-bound --out /private/first-reconciliation.json
```

Exit 0 = content match for independent review, not admission. Return exact SHA/tree, host/link receipt hashes, trial ID, fixture and runtime proof, raw k6 counters and latency, aligned cgroup samples, sampled Docker inventory count, failures and elapsed times. Keep all evidence private. Stop after this single trial and obtain reviewer/owner disposition. No automatic next trial.

## 2. Remaining competitive blockers (no scope expansion)

| Gate | Remaining closure |
|---|---|
| E01 | Independent review of exact candidate and explicit owner decision |
| E02 | Actual two-host and generator/link evidence, private routing and clock bound |
| E03 | Actual whole-stack budget, sampled container inventory and continuous/external contention evidence |
| E04 | Actual native medium fixture content and independently verified runtime/auth/index mapping |
| E05 | Competitive scheduler and raw resource integration at approved rates; B01 independent isolated create/read/delete scans plus timed updates, B08 native physical storage witness adapters |
| E06 | Exact equivalent cohorts, approved rate ladder/SLOs and feasible repetition schedule |

Existing B01 hosted isolated create/read/delete is not a timed remote CRUD workload; independent scans occur between each operation and cannot be replaced by ordinary HTTP 404. Existing B08 witness requires actual SUT native metadata and bytes, not just generator receipt. Appwrite B01/B02/B05 remain excluded, TrailBase empty ACK cohort remains separate. The 64-slot proposed rehearsal is not a feasible final schedule as-is: B07's nine 60s separate capture windows would require 540s per platform if serialized, against its 240s budget; even 3 mixed/query slots x 60s leaves no overhead in 180s. Need an approved shorter/continuous capture and exact schedule before competitive admission. No rate changes or test omissions to force fit. 5280s workload reservation +1920s overhead =7200s (120 min), setup separately reported; no cap extension.

## 3. Existing diagnostic sequence after successful first trial review

Use campaign_orchestrator.py init/reserve/run/record as documented in CAMPAIGN.md. The run action is now the reservation-bound live invocation; its process deadline inherits the reservation and campaign cap. Reserve only when SUT sampler can be ready promptly; time spent waiting consumes the reservation. No standalone child can be accepted into a newly created session. Abort on failure, do not reuse mutated fixture without independent verification. A sampled local Docker inventory is not proof of full host or cross-host continuous exclusivity. If any tooling gate fails, preserve exact evidence and perform only bounded blocker remediation. Competitive execution stays disabled.
