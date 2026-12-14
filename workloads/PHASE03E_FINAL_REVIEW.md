# Phase 03E — author closure package and independent review handoff

**Status: AUTHOR_EVIDENCE_RECONCILED / INDEPENDENT_REVIEW_REQUIRED. Competitive admission: HOLD.** This is an author-produced evidence package, not an independent review, approval, or production certification.

## Frozen evidence basis

PR #55 tested candidate `f2d7808b7cf89c14fb9afb546ef16b10a3f279c9`, tree `773c037b6e079628007f4ad5ce5a586af78c0d8b`; integrated main `2811ae24b00f524d64887eec789b3b3058379aff`, tree `773c037b6e079628007f4ad5ce5a586af78c0d8b`. All 12 workflows completed successfully on the tested candidate. The package itself changes documentation and evidence metadata only; do not represent the new PR SHA as the historical test revision. See `configs/phase03e-review-evidence.json` for exact workflow, job, artifact IDs, ZIP hashes, and per-job distinct entry hash sets. Preserve the downloaded archives before GitHub retention expires.

Author recheck: downloaded four ZIPs, matched all four ZIP SHA-256 values to GitHub artifact metadata, CRC tested archives, enumerated 45 JSON entries, matched distinct SHA-256 sets against the job log receipt hashes (12 Ruxbase, 12 Supabase, 9 Appwrite, 12 TrailBase). Recomputed sample chronology, nominal coverage or boundary bracketing, CPU and block counter monotonicity, stable I/O device sets, swap zero and unchanged OOM counters for all 45 files; checked 3 CPU/6 GiB profile and expected service counts. This recheck does not authenticate physical host exclusivity, verify every underlying HTTP response, or establish comparable trials. Thirty nominal-window entries and fifteen whole-workflow entries; Appwrite includes a post-limit probe, not another successful competitive trial. No selection of only successful performance trials.

Supabase full official gateway on shared hosted envelope, job 151582843709: B07 10/100/500 RPS, 100/1000/5000 valid, zero invalid and dropped, p95 2.627/2.294/1.553 ms; highest passing tested rate 500, saturation not reached. These are short diagnostics, not a sustainable-rate result. Block I/O charged counters observed in all 45 raw files; no network attribution, no physical disk or peak RSS claims. Historical invalid Appwrite attempt 1 artifact 16730932058 confirmed from job 151496527417; preserve prior failures.

## Scope disposition (historical Phase 03D ledger retained)

- B01: repeated isolated CRUD verified for Ruxbase, full gateway Supabase, TrailBase; Appwrite ordinary create fields/ACL NOT_EQUIVALENT; timed competitive lifecycle and cross-platform policy review pending.
- B02: hosted ordinary 80/20 mixed trials verified for Ruxbase, full gateway Supabase, TrailBase. Full-record and empty ACK/untimed readback cohorts must not be pooled. Appwrite ordinary mutation NOT_EQUIVALENT. Competitive mix not run.
- B03: diagnostic point reads and ordered queries; full gateway relation/pagination parity and query plans remain to be reviewed. No matched competitive fixture.
- B04: hosted concurrent ordinary auth including full gateway Supabase; cost and session contracts need review.
- B05: hosted repeated delivery, different subscriber/producer contracts; Appwrite scoped setup-key producer excluded from ordinary-user ranking.
- B06: all four actual hosted stacks have aligned CPU/memory and charged block I/O evidence. Host isolation, network attribution, competitive envelope and generator remain unverified. Whole-workflow and nominal-window measures separate.
- B07: finite-flat scheduler exact offers and full gateway ladder implemented and verified in CI. Report failure and first observed limit, not maximum sustainable throughput. No competitive arrival trials.
- B08: hosted file lifecycle, unlike ACL and encoding remain separate; no competitive storage trial.
- PostgreSQL remains separate reference; PocketBase excluded.

## Bounded handoff, no open-ended diagnostic development

Recommend freezing the hosted diagnostic tooling after independent review. Do not spend more effort on synthetic diagnostic expansions unless the independent reviewer identifies a concrete blocker. This recommendation is not authorization to run a competitive campaign. Phase03E independent reviewer must disposition the scope, finite scheduler, resource definitions and exclusions on the exact review PR SHA/tree, with no self-approval. Owner must accept proposed methodology and explicitly authorize any operator work.

**Mandatory remaining execution gates before ranked measurements:**

| Gate | Evidence needed | Current status |
|---|---|---|
| E01 | Independent review of methodology, raw evidence and exclusions; exact SHA/tree; explicit owner decision | REQUIRED |
| E02 | Dedicated disposable SUT and separate generator; fresh host receipts and link reconciliation; no production or active qualification host | NOT_RUN |
| E03 | Actual pinned official runtime builds/configs, full 5 CPU/6 GiB/zero-swap envelope, pre/post plus ongoing enforcement, valid session across full platform run | NOT_ESTABLISHED |
| E04 | Same canonical 100k-post fixture, seed 42, complete independent persisted scans on all four platforms and comparable indexes/cache state | NOT_ESTABLISHED |
| E05 | Private remote ordinary-user API/WS/storage transport with end-to-end identity and no exposed public endpoint; generator headroom evidence; full campaign runner and bounded abort | NOT_ESTABLISHED |
| E06 | Approved eligible cohorts and workload-specific SLOs, generator/host telemetry and common reporting; all trials retained; missing network metric explicit or owner-approved limitation | REQUIRED |
| E07 | Execute only after E01-E06, 88 minutes planned workload, 120 minutes absolute competitive measurement cap; publish only independently reviewed results | NOT_RUN |

Existing `HOST_ADMISSION.md`, `LINK_ADMISSION.md`, and `VPS_RESOURCE_ADMISSION.md` specify operator-owned preflight and short snapshot diagnostics. They do **not** implement a remote competitive run: current HTTP plans are loopback-only; live gateway/mixed/telemetry paths require hosted CI; VPS snapshots have a 900s freshness gate and no continuous session enforcement; no unified 100k seeding/campaign runner has been demonstrated. No workaround by weakening guards, opening public ports, or extending freshness blindly. First operator step is read-only two-host admission after owner authorization; use exact reviewed checkout and existing instructions. Then implement only the minimal remaining verified execution-path blockers (E03-E05) as bounded work; no rank until evidence exists.

Reviewer should re-download archives by ID, verify ZIP and entry hashes, recompute counters/coverage using exact candidate aligned_native.py, confirm each receipt against logs and inspect missing/failed cases; examine pinned topology and security contracts, distinguish hosted diagnostics from actual VPS. Record findings and disposition: APPROVE_DIAGNOSTIC_FREEZE or REQUEST_CHANGES; separately record competitive HOLD until E01-E06. Approval of documentation or green CI is not competitive authorization.
