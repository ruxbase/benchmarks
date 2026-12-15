# Exploratory two-host execution (non-ranked, proposal-implemented)

Status: owner-authorised exploratory methodology, implemented for independent
review. This path is **not** competitive qualification. The official competitive
disposition remains `BLOCKED_LINK_ADMISSION_FINAL_ATTEMPT_FAILED`; competitive
thresholds, `link_admission.reconcile`, `remote_transport.Admission`, and the
competitive planner/runner are unchanged by this path.

## Contract

- Entry points: `exploratory_trial.py run` (preflight + workload) then
  `exploratory_trial.py reconcile` (post-execution finalization) on the
  Generator, against a SUT
  endpoint bound only to its private IPv4 address (RFC1918 peer, eth1 route
  rechecked before and after the trial via the existing private-transport
  workload plumbing in `read_bench`).
- Explicit confirmations required: disposable host, exploratory authorisation,
  exclusive workload, trusted private network, and a clock bound
  (|offset| ≤ 1000 ms, uncertainty 1–100 ms). Missing any of them refuses.
- Fresh Host Pair Admission is mandatory: the binding reuses
  `link_admission.bind_session`, which enforces paired, ≤900 s-old host
  receipts, current machine/boot identity, and a clean exact checkout.
- Competitive Link Admission evidence (target + probe receipts) is mandatory
  input and is recorded verbatim by SHA-256 and status. Incomplete receipts
  are recorded as `FAILED_RECORDED_NOT_A_PASS`; passing receipts as
  `PASSED_RECORDED_NOT_CLAIMED`. Exploratory code never calls the competitive
  reconcile as a pass claim and never marks incomplete evidence as passing.
  Both receipts must bind to one preserved campaign (EX-04): identical
  profile hash, source commit/tree, session nonce, link fingerprint and
  preserved host-receipt hashes for two distinct hosts, with aligned
  ≤155 s windows. Unrelated/mismatched/malformed combinations are rejected.
  Historical nonce/commit are recorded only — they predate the trial and are
  never required to equal the fresh exploratory session. Additionally the
  preserved historical SUT/generator host receipts (`--historical-sut` /
  `--historical-generator`) must hash to the receipts' preserved host hashes
  and pair-validate at the historical time (`host_admission.pair` at the
  link window end): distinct stable machine/boot fingerprints from one
  historical host-pair campaign. Fresh boot/nonce may differ; the intended
  private endpoints are the fresh locally rechecked routes.
- Resource envelope attestation is mandatory evidence: a JSON file stating
  exactly 5 CPU / 6 GiB / 0 swap for the named platform, hashed into the
  receipt. The declaration alone never establishes success (EX-01).
- **Lifecycle (two phases, mirroring `campaign_trial.py`):** `run` performs
  only pre-execution admission/pre-verification and the workload, ending at
  `WORKLOAD_OBSERVED_REVIEW_REQUIRED` (or preserved `FAILED_RECORDED`).
  Resource/network sampling runs concurrently on the hosts during the
  workload (SUT capture started before the generator trial, as in
  `remote_resources.capture`). `run` loads only the genuine **before**
  resource observation (`--resource-before`, validated via
  `vps_envelope.validate_snapshot`); it never requires completed future
  observations. The separate `reconcile` step then loads the completed
  `REMOTE_SUT_CAPTURE` (`--resource-capture`): its before-observation must
  exactly equal the preflight one, snapshots are revalidated with
  `vps_envelope.compare` (effective cgroup limits, continuity, zero
  unassigned processes), sampled inventory via
  `remote_resources.validate_sampled_inventory`, and samples are aligned to
  the measured window via `remote_resources.align` (≥8 s covered, bracketing
  before/after observations).
- Concurrent network observations are mandatory evidence, finalized and
  validated in `reconcile` **after** execution (EX-03): JSON-lines rows
  `{timestamp_ms, trial_id, host (sut|generator), interface, private_ip,
  rx_bytes, tx_bytes[, retransmits, probe_ms]}` for both hosts — actual
  interface-counter measurements (e.g. `/proc/net/dev` on Linux hosts),
  monotonic per host — generator-clock epoch ms, covering the measured
  window with per-host gaps ≤3 s, bound to the trial ID, host private IPs
  and a non-loopback interface. Empty/stale/unrelated/non-concurrent files
  fail reconciliation. Observations are context only; network latency is
  never subtracted from application percentiles.
- Fixture: canonical medium dataset only (seed 42, 200,700 rows), enforced by
  `fixture_admission.scope`, **plus** independent native persisted-content
  verification evidence from the existing SUT seed/scan components
  (`seed_ruxbase`/`seed_appwrite` medium receipts, `live_fixture_scan`
  results), split by phase (EX-02): the **pre-trial** file
  (`--fixture-verification-pre`, loaded by `run`) proves persisted-before
  digests equal to the manifest for all 200,700 records plus ordinary
  authorization/ACL probe evidence, bound to platform, manifest, deployment
  identity (`rbbench-*` project), trial ID and a pre-window `observed_unix`.
  The **post-trial** file (`--fixture-verification-post`, loaded only by
  `reconcile`) independently proves persisted-after digests from a scan
  observed after the window, for the same deployment/trial. Pre-generated
  post observations and post observations predating the window are
  rejected. Canonical source correctness alone is insufficient.
  Mixed mode additionally requires explicit
  mutation opt-in and retains competitive equivalence exclusions
  (Appwrite B02 refused; TrailBase mixed stays the separate
  `empty_ack_plus_readback` cohort).
- Workloads (v1): `read`, `query`, `mixed` at exactly one of 100/250/500 RPS
  for 10 s, single repetition. Auth/realtime/storage modes are deliberately
  out of scope for this first exploratory path.
- Output receipts always carry `ranked_ready: false`,
  `competitive_admission: NOT_ESTABLISHED_EXPLORATORY`, and
  `actual_competitive_workloads: 0`. A workload failure (non-zero exit,
  failed/invalid-evidence trial, or contract mismatch) produces a
  `FAILED_RECORDED` exploratory receipt — failures are never suppressed or
  converted into success. Missing mandatory evidence prevents any success
  status.

## Example (Generator side, after review gates pass)

Start the SUT resource capture (`remote_resources.py capture`, 60 s sampler)
and both hosts' network counter samplers **before** the workload, then:

```sh
python3 exploratory_trial.py run --platform ruxbase --mode read --rate 100 \
  --local 10.0.0.2 --peer 10.0.0.1 --port 18090 \
  --sut /private/sut.json --generator /private/generator.json \
  --historical-sut /private/historical-sut-host.json \
  --historical-generator /private/historical-generator-host.json \
  --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json \
  --key-file /private/exploratory.key --dataset /private/medium \
  --envelope /private/envelope.json --resource-before /private/resource-before.json \
  --fixture-verification-pre /private/fixture-verification-pre.json \
  --trial-id TRIAL_ID --clock-offset-ms OFFSET --clock-uncertainty-ms BOUND \
  --out /private/exploratory-trial --confirm-disposable --confirm-exploratory \
  --confirm-exclusive-workload --confirm-trusted-private-network --confirm-clock-bound

# after the workload + SUT capture finish and post-trial scans are taken:
python3 exploratory_trial.py reconcile --trial-dir /private/exploratory-trial \
  --resource-capture /private/resource-capture.json \
  --fixture-verification-post /private/fixture-verification-post.json \
  --network-observation /private/network.jsonl
```

`tests/test_exploratory_trial.py::test_integration_real_chronological_lifecycle`
exercises this chronology with real sampler threads and a real 10 s workload
window (preflight → concurrent sampling → workload → finalization →
post-verification → reconciliation), plus stale/pre-generated rejection and
failed-workload preservation.

Ordinary-user credentials are supplied only via the existing environment
variables (`BENCH_USER_TOKEN`, etc.). HTTP over the trusted private network
is plaintext operator transport, as in the existing remote diagnostic;
endpoint application identity remains `NOT_ATTESTED`.
