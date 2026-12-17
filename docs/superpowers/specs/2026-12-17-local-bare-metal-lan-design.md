# Design: `LOCAL_BARE_METAL_LAN` benchmark profile

**Status:** Approved by the owner with amendments on 2026-12-17 (see "Owner amendments" below). Execution is partly complete and is blocked on owner-run privileged steps.  
**Date:** 2026-12-17

## Intent

Run the existing bounded, synthetic-data diagnostics with the owner's Mac as
the load generator and the dedicated Ubuntu bare-metal host as the system
under test. Keep these observations separate from historical VPS evidence and
make them explicitly non-ranked until reviewed and qualified.

## Goals

- Add an explicit `LOCAL_BARE_METAL_LAN` execution profile for a macOS
  generator and a Linux SUT on a verified private IPv4 route.
- Reuse the canonical seed-42 medium fixture (100,000 posts, 100,000
  comments, 700 supporting rows; 200,700 total), existing source pins,
  platform adapters, semantic checks, and bounded diagnostic workloads.
- Keep the SUT's complete platform stack inside the same 5 CPU / 6 GiB /
  zero-swap cgroup envelope when live headroom and cgroup checks permit it.
  Do not change host swap, the platform engines, or other services.
- Run one platform at a time, keep per-attempt raw evidence and failures, and
  emit sanitized manifests, reports, and charts only from validated evidence.
- Label every local artifact `LOCAL_LAN_DIAGNOSTIC_ONLY`, set
  `ranked_ready: false`, and keep competitive admission on `HOLD`.

## Non-goals and anti-goals

- Do not change official Linux/VPS admission thresholds or reinterpret prior
  VPS evidence, including the failed link-admission history.
- Do not merge PR #73 or #74, access production, use a VPS, alter Ruxbase,
  change security policies, or stop/modify existing Mac containers.
- Do not claim equivalence where the current ledger says otherwise. Preserve
  Appwrite B01/B02/B05 exclusions, TrailBase's separate empty-ACK cohort, and
  the open timed-CRUD and independent storage-witness gates. No substitute
  measurements, ranking, winner score, or extrapolation.
- Do not automatically install platform stacks, delete volumes, reseed
  existing data, or perform privileged SUT operations without the operator's
  explicit step and evidence.
- Do not add `iperf3` or another dependency unless an approved local check
  demonstrates it is needed.

## Constraints and current evidence

- Verified code base: `origin/main` at
  `478219115672e67d9ce6b78a3c76c91a6fd29005`. The original checkout is on
  the PR #70 branch and must remain untouched.
- The Mac is an Apple M4 Pro / macOS 15.7.3 system with 24 GiB RAM and an
  active 1-Gbps full-duplex Ethernet interface. Its private route to the SUT
  was confirmed; a short 15-packet ping check had no loss and 1.689 ms mean
  RTT. This is a bounded connectivity observation, not link-capacity
  admission.
- The Ubuntu 26.04.1 SUT is x86_64 with 8 CPU cores / 16 threads and 16 GiB
  RAM. It has cgroup v2; Docker and Compose are absent. Its host has swap
  enabled, but the requested zero-swap constraint is for the SUT container
  envelope; do not alter host swap.
- `k6` is absent on the Mac. `iperf3` is absent on both hosts. The user has
  authorized installing only dependencies required by the approved design;
  none have been installed during read-only inventory or design work.
- Existing `host_admission.py`, `link_admission.py`, and
  `network_counters.py` require Linux facilities; `exploratory_trial.py`
  accepts one platform/mode per invocation and is not the four-platform
  controller. Those official paths must not be weakened to admit macOS.
- The source lock pins source revisions but currently has unresolved image
  digests. Resolve and review immutable image identities before pulling or
  starting a stack; if a service cannot be pinned, mark that platform blocked.
  Record actual runtime image/binary identities for every attempt.
- Live local provisioning is not implemented for Supabase, Appwrite, or
  TrailBase in the current platform guides. A local execution must stop at
  setup with an explicit blocker if a complete, isolated pinned deployment
  cannot be prepared safely; CI-only launch code must not be bypassed.
- The Mac has other active Docker workloads. Inventory them read-only and
  capture generator headroom during trials; never stop them without separate
  authorization. If background contention prevents trustworthy capture,
  preserve the failure rather than implying an independent generator.
- macOS baseline suite on this branch ran 399 tests with four existing
  platform-specific errors: Linux-only `os.sched_getaffinity` in
  `test_native_runtime`, `/var` versus `/private/var` cgroup-path resolution
  in `test_resource_envelope`, and `/tmp` versus `/private/tmp` path handling
  in two Supabase validation tests. Do not weaken unrelated Linux checks to
  hide these; require Linux CI and report the macOS baseline accurately.

## Approaches considered

1. **Add a separate local profile and profile-specific evidence adapter
   (recommended).** Admit the Mac through native, read-only macOS facts and
   private-route checks; retain Linux-only SUT cgroup/runtime validation.
   Route local sessions through explicit profile-specific validation and
   receipts. This keeps the official VPS contract unchanged and makes the
   weaker local evidence visible.
2. **Generalize the official host/link admission modules for macOS.** This
   reduces some duplicated code but couples different OS and evidence
   guarantees to shared admission paths and risks changing official behavior.
   Rejected.
3. **Use an untracked manual runner.** This is initially smaller, but loses
   reproducible session binding, fail-stop journaling, tests, and durable
   result provenance. Rejected.

The request already specifies isolated local support, so approach 1 is the
selected direction.

## Proposed design

### Profile boundary

- Add a profile-specific local admission/evidence path and a bounded
  sequential campaign entry point. The user must opt into this profile
  explicitly; the existing official paths remain the default and retain
  their current contracts.
- Never synthesize Linux host receipts for the Mac. Local receipts record
  OS/hardware identity, active interface, private route, current workload
  inventory, and available generator headroom as local diagnostic evidence.
- Keep SUT-side proof Linux-specific: verify private binding, exact platform
  runtime membership, stable service identity, and the 5 CPU / 6 GiB /
  zero-swap parent cgroup using existing checks where their contracts fit.
- Bind source revision/tree, fixture digest, platform and runtime identity,
  trial ID, time window, raw workload hashes, and resource evidence in every
  local trial. Missing or stale evidence is `INCOMPLETE`/`NOT_RUN`, never zero.
- Use private output directories outside the checkout, mode 0700 for
  directories and 0600 for evidence files. Exclude credentials, resolved
  Compose models, private IPs, and raw auth material from public reports.

### Workload and sequence

- Reuse the existing Phase 04D bounded diagnostic plan and adapters; do not
  invent new rates, semantics, or retries in this profile.
- Retain its 22 diagnostic slots and 4,230-second campaign cap (2,310 seconds
  reserved workload plus 1,920 seconds overhead); keep the existing
  7,200-second competitive cap unchanged. Complete platform installation and
  fixture preparation before campaign initialization, with their own fixed
  setup deadlines and separately reported elapsed time.
- Use the established platform order (Ruxbase, Supabase, Appwrite, TrailBase)
  sequentially. Do not overlap platform stacks or use a failed/mutated
  fixture again without an independent full scan proving restoration.
- Preserve all existing workload exclusions and response cohorts. A local
  diagnostic result is not a competitive cell, and the open B01/B08 gates
  remain open.
- Keep setup distinct from measured time and bounded. If a platform's
  documented local setup path is missing or would require unsafe changes,
  stop before workload execution and preserve the blocker.
- Generate reports and charts only after validating each raw receipt against
  its plan, fixture, and resource evidence. Show missing, failed, and
  non-equivalent cells explicitly; never merge these results into historical
  VPS reports.

### Safety and admission

- Bind services only to the SUT's private LAN address and restrict access to
  the Mac generator. No public listener, proxy, redirects, real data, or
  privileged generator credentials.
- Install only the pinned load generator on the Mac and only the minimum SUT
  container runtime needed after this design and the deployment commands are
  reviewed. Do not change host swap, mount the unused NVMe, or alter unrelated
  host services.
- Require a fresh, read-only inventory immediately before each platform.
  Stop on resource headroom, network-route, identity, fixture, semantic,
  timeout, dropped-iteration, cleanup, or evidence-integrity failure. Keep
  every failed attempt; no silent retries.

## Review and completion gate

After implementation, run focused local-profile regressions and the complete
test suite in Linux CI. Do not claim success from the macOS baseline alone.
Open a dedicated PR from a branch based on verified `origin/main`; do not
merge until the applicable independent review and owner qualification gates
are satisfied.

Before any measured local workload, verify exact pinned source/runtime
identities, private-only service bindings, fresh SUT envelope and fixture
scans, and safe platform setup. If any platform cannot meet those checks, the
campaign remains partial and the report names the blocker.

## Builder calls

- The request's explicit isolation requirement determines the profile
  boundary; no alternative profile name is introduced.
- Existing scenario exclusions and semantics take precedence over four-way
  completeness. “Four-platform campaign” means four sequential platform
  attempts with explicit `NOT_RUN` / `NOT_EQUIVALENT` cells where required,
  not a fabricated complete equivalence matrix.
- The design does not add local provisioning automation. Existing platform
  setup guidance or an individually reviewed operator procedure must be
  available before stack setup; otherwise execution pauses at that platform.
- Existing SUT host swap stays enabled; only the measured container envelope
  must have zero swap.

## Owner amendments (approved 2026-12-17) and execution status

The owner approved this design with these amendments. They supersede the
Builder calls above where they differ.

1. **Local provisioning is in scope** for Ruxbase, Supabase Self-Hosted,
   Appwrite Self-Hosted and TrailBase. Reuse official self-hosted
   configurations, existing adapters, CI provisioning components, native
   fixture tools and pinned sources. Add only the missing local procedures and
   narrowly scoped automation. No general deployment framework.
2. **Immutable identities.** Resolve image digests before any stack starts.
   Keep the approved source revisions; do not silently upgrade a platform.
   A platform whose exact artifact cannot be pinned is recorded as blocked.
3. **Infrastructure** (verified read-only, sanitized):
   - Generator: Apple M4 Pro, 12 CPU cores, 24 GiB, macOS 15.7.3. Its
     Ethernet is a USB 1 Gb adapter (AX88179B, 1000baseT full-duplex). At
     inventory the Mac was under memory pressure (23 GiB used, about 10 GiB
     compressed) with other applications and a Docker Desktop VM running.
     Those processes are not ours and are not stopped.
   - SUT: Ubuntu 26.04.1 LTS, Linux x86_64, AMD Ryzen 7 3800XT (8 cores, 16
     threads), 15 GiB RAM, 4 GiB swap file (left unchanged), cgroup v2 with
     cpu, memory and io controllers, 862 GiB free. The benchmark user has no
     passwordless sudo. Docker is absent. UFW is enabled with default deny.
   - Correction to the approved inventory: an **iperf3 server** is running on
     the SUT as a system service (listening on all interfaces, port 5201,
     unrelated to this work). It is unreachable from the Mac. It is not ours
     and has not been stopped or changed.
4. **Dependencies.** k6 v2.4.0 darwin/arm64 is installed on the Mac under a
   private directory. Its archive SHA-256 matches the upstream checksum file.
   On the SUT, Docker Engine and Compose require root: the owner runs
   `scripts/local-lan/sut-docker-install.sh`. The benchmark user does not receive
   a password. iperf3 is not installed: the network check uses a standard
   library TCP probe and k6 over HTTP.
5. **Network readiness** (bounded). ICMP, 200 probes at 0.2 s:
   0.0 percent loss, RTT p50 1.70 ms, p95 2.06 ms, p99 4.65 ms, max 12.32 ms,
   mean successive difference 0.37 ms. No probe exceeded 20 ms. TCP and HTTP
   delivery probes were blocked by UFW (the SUT drops the Mac's TCP
   connections), so application-path readiness is not established yet. The
   owner's rules in `scripts/local-lan/sut-envelope-and-firewall.sh` open only the
   assessment ports, then the platform ports, from the Mac address.
6. **Image pins.** `configs/local-lan-images.json` records every digest and
   amd64 platform check from registry metadata only (no pulls). All 11
   Supabase and 18 Appwrite images resolve with linux/amd64. TrailBase's
   `v0.37.5` tag does not exist; the release image `0.37.5` is pinned instead.
   Ruxbase's Dockerfile pins are still present in the registry, but the
   golang tag now points to a different index, so the pinned digest is kept.
7. **Fixture.** The canonical medium fixture was generated locally: seed 42,
   100 tenants, 200 users, 400 categories, 100,000 posts, 100,000 comments;
   200,700 rows. `dataset.py verify` passes. Native persisted-content
   verification happens after each platform is seeded.
8. **Predeclared local subset** (within the Phase 04D contract, 1,800 s cap):
   - Runnable, all four platforms: read (B07), query (B03) and auth (B04),
     12 slots.
   - Runnable, Ruxbase, Supabase and TrailBase only: mixed (B02) and realtime
     (B05), 6 slots. Appwrite B02 and B05 stay `NOT_EQUIVALENT`, per the
     existing exclusion. TrailBase's mixed slot stays a separate empty-ACK
     cohort.
   - `NOT_RUN`: storage lifecycle (B08, independent storage witness still
     open), timed CRUD (B01, blocked), concurrent (B06, required separately).
   - Load: warm-up and trial at 100 RPS for 10 s each. Mixed stays at 10 RPS
     for 10 s, its existing limit. About 18 x 20 s = 360 s scheduled, well
     below 1,800 s. Exact durations are confirmed from the workload files
     before execution.
9. **Generator headroom gate (proposed).** Before each trial, record Mac
   memory pressure, compressed memory, swap activity and other CPU load. A
   trial with sustained memory pressure, generator sampler gaps above the
   accepted bound, or dropped iterations is recorded as failed, never repeated.
10. **Blockers at this point:**
    - Docker Engine and Compose absent on the SUT (privileged; owner script).
    - UFW blocks the Mac's TCP connections to the SUT (privileged; owner
      script). Docker-published ports are not filtered by UFW, so the
      `DOCKER-USER` rules in the same owner script are required before any
      platform publishes a port to the LAN.
    - Docker Hub limits anonymous pulls. Pulling about 40 images may need an
      authenticated pull or a longer window.
11. **Governance.** Work continues on `feat/local-bare-metal-lan` in its
    worktree. PR #73 and PR #74 are not merged or changed. The new PR is opened
    as a draft, with no automatic merge.
