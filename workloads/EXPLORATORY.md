# Exploratory two-host execution (non-ranked, proposal-implemented)

Status: owner-authorised exploratory methodology, implemented for independent
review. This path is **not** competitive qualification. The official competitive
disposition remains `BLOCKED_LINK_ADMISSION_FINAL_ATTEMPT_FAILED`; competitive
thresholds, `link_admission.reconcile`, `remote_transport.Admission`, and the
competitive planner/runner are unchanged by this path.

## Contract

- Entry point: `exploratory_trial.py run` on the Generator, against a SUT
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
  never required to equal the fresh exploratory session.
- Resource envelope attestation is mandatory evidence: a JSON file stating
  exactly 5 CPU / 6 GiB / 0 swap for the named platform, hashed into the
  receipt. The declaration alone never establishes success (EX-01): a
  `REMOTE_SUT_CAPTURE` resource-capture file is also required, assembled on
  the SUT from the existing platform/native envelope snapshots
  (`platform_envelope`/`native_envelope`, VPS observation shape) plus
  `aligned_native` sampler samples and sampled-inventory checks. Offline
  validation reuses `vps_envelope.compare`/`validate_snapshot` (effective
  cgroup limits, platform identity, continuity, zero unassigned processes,
  stable snapshot/no-stricter-limits), `remote_resources.validate_sampled_inventory`,
  and `remote_resources.align` against the measured workload window
  (≥8 s covered, capture bracketing the window, zero-swap samples). The
  capture session source commit/tree must equal the fresh admission binding.
- Concurrent network observations are mandatory evidence, finalized and
  validated **after** execution (EX-03): JSON-lines rows
  `{timestamp_ms, trial_id, host (sut|generator), interface, private_ip}`
  for both hosts, generator-clock epoch ms, covering the measured window
  with per-host gaps ≤3 s, bound to the trial ID, host private IPs and a
  non-loopback interface. Empty/stale/unrelated/non-concurrent files fail
  the trial (`FAILED_RECORDED`). Observations are context only; network
  latency is never subtracted from application percentiles.
- Fixture: canonical medium dataset only (seed 42, 200,700 rows), enforced by
  `fixture_admission.scope`, **plus** independent native persisted-content
  verification evidence (EX-02) from the existing SUT seed/scan components
  (`seed_ruxbase`/`seed_appwrite` medium receipts, `live_fixture_scan`
  results): `native_fixture_content_verified: true`, persisted before/after
  table digests equal to the manifest for all 200,700 records, per-table
  verified row counts, ordinary authorization/ACL probe evidence
  (Ruxbase `probes` accounting or ordinary/foreign/anonymous counter
  accounting), bound to platform, dataset manifest, deployment identity
  (`rbbench-*` project) and this trial ID. Canonical source correctness
  alone is insufficient. Mixed mode additionally requires explicit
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

```sh
python3 exploratory_trial.py run --platform ruxbase --mode read --rate 100 \
  --local 10.0.0.2 --peer 10.0.0.1 --port 18090 \
  --sut /private/sut.json --generator /private/generator.json \
  --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json \
  --key-file /private/exploratory.key --dataset /private/medium \
  --envelope /private/envelope.json --resource-capture /private/resource-capture.json \
  --fixture-verification /private/fixture-verification.json \
  --network-observation /private/network.jsonl \
  --trial-id TRIAL_ID --clock-offset-ms OFFSET --clock-uncertainty-ms BOUND \
  --out /private/exploratory-trial --confirm-disposable --confirm-exploratory \
  --confirm-exclusive-workload --confirm-trusted-private-network --confirm-clock-bound
```

Ordinary-user credentials are supplied only via the existing environment
variables (`BENCH_USER_TOKEN`, etc.). HTTP over the trusted private network
is plaintext operator transport, as in the existing remote diagnostic;
endpoint application identity remains `NOT_ATTESTED`.
