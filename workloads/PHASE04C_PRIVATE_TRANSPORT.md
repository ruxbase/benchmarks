# Phase 04C.1 — bounded private remote read/query transport

This is operator-only diagnostic plumbing, not a competitive runner or permission to expose a service. Keep the local CLI loopback-only. The new launcher accepts only an explicit RFC1918 SUT address, distinct generator address, port 1024–65535, clean exact checkout, fresh same-session two-host receipts and both raw passing private link receipts. The ephemeral link key rebinds the exact pair of addresses; the route is checked before and after each trial. The fingerprint is not a signature or proof of application identity. The operator must independently verify the SUT API endpoint, source/runtime identity, exclusive private firewall, and encrypted/trusted network before sending any credential. No firewall or binding changes are automated; HTTP itself is plaintext. Never use production or real customer tokens.

After the separate host/link procedure in LINK_ADMISSION.md succeeds, run from the generator with ordinary synthetic credentials in the environment and the same verified medium fixture:
```sh
timeout 90s python3 remote_transport.py --platform ruxbase --mode read \
  --local GENERATOR_PRIVATE_IP --peer SUT_PRIVATE_IP --port 18090 \
  --sut /private/sut.json --generator /private/generator.json \
  --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json \
  --key-file /private/link.key --dataset /private/medium --out /private/remote-read \
  --confirm-disposable --confirm-trusted-private-network
```
Use the actual approved native API/gateway port for each stack. For Supabase use the normal gateway path, not direct REST; provide only the ordinary user token and anon key. Appwrite requires ordinary JWT and project. Repeat separately with query mode if desired. Exactly one 10 RPS / 10-second trial per invocation, with existing k6 scheduler, canonical semantic validation and three positive/foreign/anonymous checks before and after. No proxy variables forwarded, redirects disabled. Route/receipt changes or missing checks fail closed. Keep private plan and raw evidence local; plan contains the private IP, never upload it. No link key is passed to k6. New receipt kinds are deliberately not accepted by the old local report extractor. No write/mixed, realtime, storage, ranked measurements, remote resource collection or competitive runner here. Actual two-host execution and endpoint identity/transport admission remain open; no claim of physical independence or cryptographic identity. Fresh CI required. 120-minute competitive measurement ceiling unchanged.

## Phase 04C.2 — mixed diagnostic and SUT resource alignment

PR #60 merged 9004c16553acb97ed9f59383bfe04d103ff4cb7e; 12/12 CI, actual two-host execution NOT_RUN. Add --mode mixed --allow-mutations for Ruxbase, Supabase official gateway and TrailBase only, fixed 80/20, tenant 0, owner 0, 10 RPS, 10 seconds, one trial. Appwrite excluded; full-record vs empty-ACK cohorts remain distinct. Native ordinary-user mutation and restoration are checked; on any outcome discard the disposable fixture unless a separate independent full scan proves exact restoration. Do not reuse a timed-out fixture. Existing read/query CLI is unchanged; no automatic remote B04/B05/B08 yet.

Use a unique random 32-hex trial ID on both hosts. Run the SUT capture first with the same host/link receipts and model/native arguments documented in VPS_RESOURCE_ADMISSION.md (no changes to privileged setup):

```sh
python3 remote_resources.py capture --platform ruxbase --project PROJECT --original /private/original.json --effective /private/effective.json --sut /private/sut.json --generator /private/generator.json --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json --trial-id TRIAL_ID --out /private/sut-capture.json --confirm-disposable
```

When the SUT sampler prints ready, run the preceding generator command with --trial-id TRIAL_ID (and optionally the explicit mixed flags). 60 seconds of bounded whole-parent cgroup sampling, before/after VPS identity snapshots, no service control. The 5 CPU/6 GiB profile remains proposed. Transfer the raw receipt privately and align using separately observed clock offset (SUT minus generator) and conservative uncertainty bound, in milliseconds, covering the entire trial:

```sh
python3 remote_resources.py reconcile --workload /private/remote-read/receipt.json --capture /private/sut-capture.json --summary /private/remote-read/trial-1.json --clock-offset-ms OBSERVED_OFFSET --clock-uncertainty-ms OBSERVED_BOUND --confirm-clock-bound --out /private/aligned.json
```

The bound must be 1–100 ms; no default or inferred clock equality. Only intervals certainly inside the nominal arrival window contribute, with the existing >=70% coverage gate. A supplied bound is not authenticated or independently measured by this tool; reviewer must inspect actual time-sync evidence. Output is REVIEW_REQUIRED, not ranked or continuous resource enforcement. No cross-host network I/O attribution; preserve NOT_MEASURED. Keep raw artifacts private. No competitive run; no change to 120-minute measurement deadline.

Reconciliation independently revalidates the raw k6 summary against the recorded counters, latency, mutation evidence and exact scenario timestamp; hashes the raw summary, capture and workload receipt. This is consistency checking, not authenticated evidence provenance.

## Phase 04C.3a — ordinary remote features

PR #61 merged, 12/12 CI; two-host proof remains NOT_RUN. New operator-only remote_features.py reuses the same explicit private admission and exact medium fixture. Each invocation requires a unique trial ID and private mode-0600 regular JSON credential file (never upload it), a new output file outside checkout, explicit disposable/trusted-network confirmation. The standard host/link CLI arguments are the same as remote_transport.py. Example:

```sh
timeout 110s python3 remote_features.py --platform ruxbase --mode auth --local GENERATOR_PRIVATE_IP --peer SUT_PRIVATE_IP --port 18090 --sut /private/sut.json --generator /private/generator.json --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json --key-file /private/link.key --dataset /private/medium --credentials /private/auth.json --trial-id TRIAL_ID --out /private/auth-result.json --confirm-disposable --confirm-trusted-private-network
```

Auth: JSON object with users mapping of exactly eight canonical owner accounts (tenants 0–7, IDs u00000000000000, u00000000000002, ...), each email/password. Add anon for Supabase or project for Appwrite; never use service-role/setup keys. Two waves of four, exact ordinary identity, authorized/foreign/anonymous reads and native session cleanup; Ruxbase stateless token discard is not revocation. 90s accounting cap. Not a sustained login-rate claim.

Realtime: --mode realtime --allow-mutations, only Ruxbase and TrailBase native SSE, one round (4 acknowledged updates, 6 unique event/subscriber pairs, two restored rows), original anonymous/subscriber semantics and TrailBase sequence validation retained. Credentials JSON owner/foreign tokens and peer for TrailBase; pre/post ordinary authorization checks. 60s accounting cap and external timeout required; discard fixture unless independently verified restored, including timeout/failure. Appwrite scoped-key producer remains excluded; Supabase remote WS remains pending.

Storage: --mode storage-download --storage-object with a JSON selector, for an independently provisioned protected object of exact storage_repeat.DATA bytes; owner/foreign tokens, peer for Supabase and TrailBase, anon key for Supabase, project for Appwrite. Select Ruxbase record_id x + 14 lowercase hex, TrailBase record_id positive native decimal string, Appwrite file_id f + 14 lowercase hex, Supabase file_id f + 14 lowercase hex + .bin. Fixed bucket/collection paths only. Exact owner bytes, foreign/anonymous denial, peer bytes where established, repeated owner read and canonical post isolation checks. 60s accounting cap. This is a read-only protected-download probe, not B08 upload/delete lifecycle or cleanup certification; operator must preserve independent SUT setup/readback/cleanup evidence. No public port, privileged credential, ranking, full feature resource alignment or owner approval implied. Keep results private; cap 120min unchanged.

## Phase 04C.3b — WebSocket, ordinary storage API lifecycle, feature resource alignment

Supabase --mode realtime --allow-mutations now selects the official private gateway only, with owner/peer/foreign/anon credentials. Python validates the private link; Node independently rejects non-RFC1918 literal origins and invalid ports, receives secrets on stdin with a scrubbed environment. Same 4 measured mutations, 6 subscriber pairs, 3 restoration pairs, 4 closed sockets, no stream errors, no anonymous delivery. Appwrite privileged producer remains excluded. No authenticated endpoint or encryption proof from this tool.

For --mode storage-lifecycle --allow-mutations, use the same ordinary token file as storage-download; do not pass --storage-object. Operator must provision the original protected collection/bucket/record API and ACLs on the dedicated SUT in advance; no setup key on generator. Uses trial-derived synthetic IDs, one native upload, exact owner download and foreign/anonymous denial, peer where established, negative upload/delete (Ruxbase also update) probes, owner delete and ordinary post-delete checks. Appwrite remains owner-only, TrailBase base64, Supabase binary and Ruxbase record/file. Do not pool unlike policies or encodings. Result is API_LIFECYCLE_OBSERVED_REVIEW_REQUIRED, not B08 PASS: independent negative-create absence, exact backend metadata/ACL and persisted/physical cleanup require SUT-local observation; no inference from ordinary 404. Preserve negative IDs and discard fixture on any outcome unless independent full scan establishes restoration. Do not reuse trial IDs or run against real data. External timeout 110s recommended for auth/lifecycle, 80s for realtime/download. No automated privileged cleanup; failures remain incomplete.

Feature telemetry: use remote_resources.py capture with --feature-window (120s instead of 60s) and the same unique trial ID, then run remote_features.py on the generator. Offline use remote_resources.py reconcile-feature --workload /private/feature.json --capture /private/sut-capture.json --clock-offset-ms OBSERVED_OFFSET --clock-uncertainty-ms OBSERVED_BOUND --confirm-clock-bound --out /private/feature-aligned.json. Whole-workflow window includes ordinary pre/post checks and native cleanup, excludes pre-admission and route reconciliation; generator monotonic/wall agreement checked, SUT clock bound still operator declared, only certainly in-window intervals and >=70% coverage, minimum 3 seconds. Short operations or missing evidence must remain INCOMPLETE, never assumed zero. No continuous enforcement, signed provenance, ranking, independent storage verification or actual two-host proof asserted. Competitive ceiling unchanged.

## 04C closure evidence contract (partial)

Use storage_witness.py to reconcile a separately collected, SUT-local normalized export against one completed remote storage API lifecycle receipt. This is offline content validation, not a live capture adapter or proof of independent origin. Preserve the raw native exports and their hashes. On a fresh otherwise empty protected storage scope, capture before/after empty metadata and physical storage counts; during the workflow capture the exact single owner object after negative create attempts, including native owner/tenant mapping, ACL and actual byte digest. For Supabase and TrailBase normalize tenant-read/owner-mutation policy only after inspecting the original rules, for Ruxbase use the protected record/file policy, for Appwrite preserve exact owner read/delete ACL. Snapshot format and example are in tests/test_storage_witness.py. Independent observer must inspect actual storage backend and timestamp evidence, not copy the generator receipt or fixture. A single live snapshot cannot rule out transient unauthorized persistence. No privilege is transported or command executed by the checker.

```sh
python3 storage_witness.py --workload /private/feature.json --witness /private/storage-export.json --clock-offset-ms OBSERVED_OFFSET --clock-uncertainty-ms OBSERVED_BOUND --confirm-clock-bound --out /private/storage-reconciliation.json
```

Result remains CONTENT_MATCH_REVIEW_REQUIRED / HOLD. No actual SUT evidence collected in CI or by this change. Automated platform-specific capture adapters and independent review remain required; do not claim B08 PASS or reuse a mutated fixture on this basis alone.

The live checkpoint must fall conservatively within the generator's confirmed-present interval: after successful owner/peer and denial download checks and before the owner delete. A missed or too-short interval remains incomplete; the timed operation is not delayed to manufacture a checkpoint. Pre-change receipts without these timestamps are not eligible for this checker.
