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
  `link_admission.main` records `ended_unix` only on success, so a
  non-passing receipt may lack it; a passing receipt must carry it and a
  present value is always validated. A missing end is never filled in: the
  probe must still start inside the serve window, and a serve receipt without
  an end bounds that window at 155 s.
  Historical nonce/commit are recorded only — they predate the trial and are
  never required to equal the fresh exploratory session. Additionally the
  preserved historical SUT/generator host receipts (`--historical-sut` /
  `--historical-generator`) must hash to the receipts' preserved host hashes
  and pair-validate at the historical time (`host_admission.pair` at the
  serve window end, or its start when that receipt has no end): distinct
  stable machine/boot fingerprints from one
  historical host-pair campaign. Fresh boot/nonce may differ; the intended
  private endpoints are the fresh locally rechecked routes.
- Resource envelope attestation is mandatory evidence: a JSON file stating
  exactly 5 CPU / 6 GiB / 0 swap for the named platform, hashed into the
  receipt. The declaration alone never establishes success (EX-01).
- **Lifecycle (two phases, mirroring `campaign_trial.py`):** `run` performs
  only pre-execution admission/pre-verification and the workload, ending at
  `WORKLOAD_OBSERVED_REVIEW_REQUIRED` (or preserved `FAILED_RECORDED`).
  Resource/network sampling runs concurrently on the hosts during the
  workload (SUT capture started before the generator trial, via the isolated
  `exploratory_resources.py capture` below). `run` loads only the genuine **before**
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

## Exploratory resource capture (isolated SUT-side path)

`remote_resources.py capture` is the **competitive** capture. It calls
`vps_envelope.session()` -> `link_admission.reconcile()`, which requires passing
competitive Link Admission, so it correctly refuses the preserved failed
receipts and is unchanged. The exploratory trial uses
`exploratory_resources.py capture` instead. It runs the same actual mechanisms
(`vps_envelope.capture` cgroup/deployment snapshots and continuity,
`remote_resources.InventorySampler` cgroup sampling and Docker/native
inventory), but binds the session as follows. All of it is mandatory:

- fresh Host Pair Admission (`link_admission.session_identity` -> `host_admission.pair`,
  <=900 s old) and the SUT's current machine/boot identity and clean checkout
  (`vps_envelope.live_host`);
- the four confirmations (`--confirm-disposable --confirm-exploratory
  --confirm-exclusive-workload --confirm-trusted-private-network`), RFC1918
  `--local` (SUT) / `--peer` (Generator) addresses, a valid `--api-port`, and a
  checked private route (`link_admission.route`);
- the preserved historical target/probe Link Admission receipts and historical
  SUT/Generator host receipts, validated as one campaign
  (`exploratory_trial.assess_link_evidence`) and recorded verbatim in the
  session as `FAILED_RECORDED_NOT_A_PASS` (never as a pass);
- this host must be the machine named by the preserved historical host
  receipt (`exploratory_trial.check_current_host_is_historical`: the nonce-salted
  machine fingerprint is recomputed with the historical nonce). Boot identity
  and nonce may differ from the historical session;
- the session carries `exploratory: true`, the trial ID, the fresh host-receipt
  and link-receipt hashes and the private endpoint pair. `exploratory_trial.py
  run` and `reconcile` refuse a resource observation whose session does not
  equal this trial's binding (trial, source commit/tree, host and link hashes,
  endpoint), and `remote_resources.reconcile*` refuse exploratory captures.

The genuine **before** observation is written atomically (0600) to
`--before-out` once the SUT sampler is running, before the "SUT sampler ready"
line, so the Generator can load it with `--resource-before` while sampling is
active. The completed `REMOTE_SUT_CAPTURE` (`--out`) is written only after the
sampler stops and the after observation is taken. Private-endpoint containment
is the checked RFC1918 route plus the endpoint binding above; this tool does
not inspect the application's listening socket, so the operator must bind the
SUT endpoint to its private IP only.

## Operator runbook (gated: do not execute without owner approval)

Run from the same exact clean checkout on both hosts. Keep every file outside
the checkout. The shell variables below are examples; `TRIAL_ID` is a fresh
32-hex value used on both hosts. The historical evidence (`hist-*`, `link-*`)
is the preserved failed Link Admission campaign; it is never regenerated.

```sh
# 0. Generator and SUT: one fresh trial ID and one fresh host-session nonce.
python3 -c 'import secrets; print(secrets.token_hex(16))'   # TRIAL_ID
python3 -c 'import secrets; print(secrets.token_hex(16))'   # NONCE (shared by both hosts)

# 1. Both hosts, started together (see HOST_ADMISSION.md). Then pair-check on the Generator.
python3 host_admission.py capture --role sut --nonce NONCE --data-dir DATA_DIR --out /private/fresh-sut.json --confirm-disposable
python3 host_admission.py capture --role generator --nonce NONCE --data-dir DATA_DIR --out /private/fresh-generator.json --confirm-disposable
python3 host_admission.py pair --sut /private/fresh-sut.json --generator /private/fresh-generator.json --out /private/host-pair.json
# Copy both fresh receipts to both hosts. Everything below must finish within
# 15 minutes of these receipts (the pair is re-validated at the after observation).
```

SUT: deploy the platform inside the 5 CPU / 6 GiB / zero-swap slice as in
`VPS_RESOURCE_ADMISSION.md` (`vps_envelope.py prepare` / `verify-model`), with the
API bound to the SUT private IP only. Generator: write the ephemeral link key
(`python3 -c 'import secrets; print(secrets.token_hex(32))' > /private/exploratory.key && chmod 600 /private/exploratory.key`),
the envelope attestation `/private/envelope.json`
(`{"schema":1,"platform":"ruxbase","cpu":5,"memory_bytes":6442450944,"swap_bytes":0}`),
and the pre-trial fixture verification `/private/fixture-verification-pre.json`
(contract below).

```sh
# 2. SUT. Starts the 60 s sampler, publishes the genuine before observation, then prints
#    "SUT sampler ready; run the single generator trial now."
python3 exploratory_resources.py capture --platform ruxbase --project PROJECT \
  --original /private/original.json --effective /private/effective.json \
  --local SUT_IP --peer GENERATOR_IP --api-port 18090 \
  --sut /private/fresh-sut.json --generator /private/fresh-generator.json \
  --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json \
  --historical-sut /private/hist-sut.json --historical-generator /private/hist-generator.json \
  --trial-id TRIAL_ID --before-out /private/before-observation.json --out /private/sut-capture.json \
  --confirm-disposable --confirm-exploratory --confirm-exclusive-workload --confirm-trusted-private-network

# 3. As soon as the ready line appears, on BOTH hosts (counters in generator-clock ms;
#    OFFSET is the declared SUT-minus-generator clock offset on the SUT, 0 on the Generator):
python3 network_counters.py --trial-id TRIAL_ID --host sut --interface IFACE --private-ip SUT_IP --peer GENERATOR_IP --clock-offset-ms OFFSET --seconds 70 --out /private/net-sut.jsonl
python3 network_counters.py --trial-id TRIAL_ID --host generator --interface IFACE --private-ip GENERATOR_IP --peer SUT_IP --seconds 70 --out /private/net-generator.jsonl

# 4. Copy /private/before-observation.json from the SUT to the Generator (secure channel), then,
#    within about 15 s of the ready line, on the Generator:
python3 exploratory_trial.py run --platform ruxbase --mode read --rate 100 \
  --local GENERATOR_IP --peer SUT_IP --port 18090 \
  --sut /private/fresh-sut.json --generator /private/fresh-generator.json \
  --historical-sut /private/hist-sut.json --historical-generator /private/hist-generator.json \
  --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json \
  --key-file /private/exploratory.key --dataset /private/medium \
  --envelope /private/envelope.json --resource-before /private/before-observation.json \
  --fixture-verification-pre /private/fixture-verification-pre.json \
  --trial-id TRIAL_ID --clock-offset-ms OFFSET --clock-uncertainty-ms BOUND \
  --out /private/exploratory-trial --confirm-disposable --confirm-exploratory \
  --confirm-exclusive-workload --confirm-trusted-private-network --confirm-clock-bound
# exit 0 = WORKLOAD_OBSERVED_REVIEW_REQUIRED only; exit 2 = refused or FAILED_RECORDED (kept).

# 5. After the SUT capture command exits 0 and the counters finish: copy
#    /private/sut-capture.json and /private/net-sut.jsonl to the Generator, take the
#    post-trial fixture verification (contract below), then on the Generator:
cat /private/net-generator.jsonl /private/net-sut.jsonl > /private/network.jsonl
python3 exploratory_trial.py reconcile --trial-dir /private/exploratory-trial \
  --resource-capture /private/sut-capture.json \
  --fixture-verification-post /private/fixture-verification-post.json \
  --network-observation /private/network.jsonl
# success is only status EXPLORATORY_OBSERVED_REVIEW_REQUIRED (still ranked_ready=false).
```

Timing: the capture is a fixed 60 s window; the 10 s workload window must lie
fully inside the sampled span, so step 4 must start promptly after the ready
line. A late or early generator run fails bracket validation at reconcile and is
recorded, never repaired. `--out`, `--before-out` and network files are
exclusive-create: use new paths for every attempt and keep failed ones.

Fixture verification contract (`fixture-verification-pre/post.json`, one JSON
object, platform-native evidence from the existing seed/scan components): the
fields enforced by `exploratory_trial.validate_fixture_verification_{pre,post}`
(`platform`, `status: DIAGNOSTIC_PASS`, `ranked_ready: false`, `trial_id`,
`project` or `deployment_id` (`rbbench-*`), `fixture` equal to the medium
manifest, `native_fixture_content_verified: true`, `observed_unix`,
`persisted_before` (and `persisted_after` for post) equal to the manifest tables,
`verified_rows`, and authorization probe evidence for pre). On Docker platforms
`reconcile` also requires that identity to equal the captured compose project;
set `deployment_id` when a receipt's `project` is an application-level project,
as in the Appwrite seed. The current
`seed_*` receipts do not emit `trial_id` or `observed_unix`; producing these two
receipts from the existing scan components is an open prerequisite (see PR #70).

`tests/test_exploratory_resources.py` exercises this chronology through the
real `exploratory_resources.main` and `exploratory_trial.run/reconcile` entry
points (before observation available while the sampler runs, completed capture
only afterwards, reconcile binding trial, hosts, source, runtime and workload
window), and `tests/test_exploratory_trial.py::test_integration_real_chronological_lifecycle`
covers the generator-only lifecycle.

Ordinary-user credentials are supplied only via the existing environment
variables (`BENCH_USER_TOKEN`, etc.). HTTP over the trusted private network
is plaintext operator transport, as in the existing remote diagnostic;
endpoint application identity remains `NOT_ATTESTED`.
