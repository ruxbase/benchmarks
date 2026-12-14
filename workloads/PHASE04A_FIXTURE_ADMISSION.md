# Phase 04A — exact competitive fixture content gate (E04, partial)

PR #56 merged 867346f6af26ffe8f69fd2af1deeb68f0c8a9016, 9/9 CI on 7973eac3d06e551207c7a701a48b6be566f4a4ee. No independent review submission observed on PR #56; E01 remains REQUIRED. No operator admission or actual VPS run authorized by this merge. Continue only bounded preparation of execution blockers.

## Canonical fixture

Use the existing medium profile, seed 42: 100,000 posts, 100,000 comments, 100 tenants, 200 users, 400 categories, **200,700 total rows**. Generate once outside the checkout and verify on each host.

```sh
python3 dataset.py generate --profile medium --seed 42 --out /tmp/rb-medium
python3 dataset.py verify --dir /tmp/rb-medium
```

The dedicated 5-minute CI preparation checks the existing Appwrite read-only ACL payload export, Supabase SQL export and actual SQLite import (synthetic auth shim) at full medium size. This is not native API provisioning or performance measurement. Ruxbase uses the same canonical fixture via its existing ordinary schema/batch setup path; medium API provisioning is untested. No credentials or generated datasets are uploaded.

## Operator scan contract (after explicit host authorization)

After each actual platform load and before measurement, use a separate read-only persisted scan of all five tables. Ruxbase existing paginated privileged verification, Supabase read-only SQL, Appwrite existing setup-key readback, TrailBase read-only SQLite are starting points; their actual medium export integration is still pending. Do not use the generator or seed file as if it were a runtime scan. Normalize only native metadata (logical ID, native boolean representation, omit private auth IDs); never regenerate content, repair errors or discard missing/extra rows. Write exactly five canonical ASCII JSONL files named tenants/users/categories/posts/comments.jsonl, in logical-ID order, via dataset.encoded; no credentials or user metadata beyond synthetic canonical columns. Preserve raw native evidence privately and bind it to the actual runtime, source revision, operator, timestamps, auth mapping, ACLs and indexes for independent review. Privileged scan is setup/verification only, not timed.

```sh
python3 fixture_admission.py scan --platform ruxbase --fixture /tmp/rb-medium --scan /tmp/rb-ruxbase-scan --out /tmp/rb-ruxbase-scan.json
# Repeat for supabase, appwrite, trailbase with distinct actual scan folders.
python3 fixture_admission.py compare --fixture /tmp/rb-medium --ruxbase /tmp/rb-ruxbase-scan.json --supabase /tmp/rb-supabase-scan.json --appwrite /tmp/rb-appwrite-scan.json --trailbase /tmp/rb-trailbase-scan.json --out /tmp/rb-fixture-comparison.json
```

The checker compares every canonical byte against the deterministic fixture, rejects altered values/types, truncated/extra/duplicate/out-of-order rows, missing files and symlinks. A successful result means only content matches; submitted scan provenance is not authenticated. An attacker can copy fixture files or fabricate receipts, so E04 remains HOLD until live platform export adapters and independent runtime/auth/index verification exist. No claim of equivalent native ACLs. Appwrite B01/B02/B05 exclusions and TrailBase ACK cohorts preserved.

## Next bounded execution gates

E01 independent review and owner decision; E02 actual two-host preflight/link; E03 actual shared 5 CPU/6 GiB envelope and continuous enforcement; E04 real platform 100k loads plus scans; E05 private remote transport and unified runner; E06 approved cohorts/SLOs. Phase 04A changes only preparation and content reconciliation, not production, workload timing, fixture schema or policies. Competitive cap 7200 seconds (5280 planned workload). No ranked execution.

Phase 04A verified: PR #57 merged 78b6917d740e5a3b98d8a904a4645dd2379450b8, candidate de9cc3a829af440944e368114a7d216ed3d2bfc7, 10/10 CI; full medium preparation run 49295336655 job 151673097941 OFFLINE_PREPARATION_VERIFIED, 200700 rows, exact SQLite hashes and Appwrite payload/SQL exports. Phase 04B.1 candidate: two actual native medium seed-only jobs (full official Supabase 11-service gateway and pinned TrailBase binary), same 100k posts +100k comments seed42, native auth mappings, all-table strict canonical observed SHA256 before/after ordinary authorization probes, no timed workload, no shared resource admission. Existing hosted isolation and timeout caps unchanged, ordinary diagnostic paths unchanged. Five new regressions authored, fresh CI required. Supabase scans use quiescent per-statement snapshots; SQLite read-only transaction. No actual medium live success yet. Ruxbase and Appwrite medium API provisioning remain open; E01 independent review and E02/E03/E05/E06 gates remain required. No ranked runs or engine/policy changes.

Phase 04B.1 verified: PR #58 merged b2457f6bb33a4c405f69f30ee1e7118d234bb54c, candidate 9348f63c5766380e61354ce42b26fe7933f7e486, 12/12 CI; medium native run 49296976427 jobs 151678847856 TrailBase (artifact 16755742875) and 151678848323 Supabase (artifact 16756600883), native_fixture_content_verified=true, both 200700 canonical rows. Supabase elapsed 127.332s including setup/cleanup, TrailBase process cleanup PASS. Phase 04B.2 candidate extends medium seed-only to Ruxbase existing 25-record native batches and Appwrite official 100-row bulk-create (pinned upstream TablesDB Rows/Create.php, parent Documents/Create.php and app/init/constants.php default APP_LIMIT_DATABASE_BATCH=100). Appwrite exact per-row $id/$permissions acknowledgement, cursor scan before/after ordinary authorization probes, exact content/ACL and count, no upsert or retry, no direct DB writes. Ruxbase hashes observed projected rows on native paginated reads and rechecks all tables after ordinary probes, running build generation rechecked. Existing setup timeout limits (Ruxbase outer 750s with 720s client, Appwrite outer 1250s with 840s client) unchanged except medium Ruxbase client budget; actual completion not yet verified, timeout is INCOMPLETE. Three new regressions authored, not run locally. Existing hosted-only isolation, pinned official topology, no timed workload, no shared envelope or competitive admission; Appwrite write exclusions remain. No engine/policy changes, 120min competitive cap unchanged.

Phase 04B.2 verified: PR #59 merged 0b2fa3c348a0af56275efbd17811e58a6c6f3f0b; candidate a52905409ad0e91fd32c5f55196951f9c2e7575c, tree 79023ace9b9d2a721bb81610bc6592df89f34ac7; 10/10 workflow runs. Medium native run 49303012671 4/4 PASS; Ruxbase job 151700034690 artifact 16761589888 (10068 HTTP calls, runtime_generation_verified=true), Appwrite job 151700034492 artifact 16760680702 (380.488s total, cleanup PASS), Supabase job 151700034130 artifact 16760670066 (136.768s total, cleanup PASS), TrailBase job 151700034551 artifact 16759918454 (process cleanup PASS). All four logs report native_fixture_content_verified=true, 200700 canonical rows. Historical failed run retained. Hosted native content evidence only; operator E04 and independent review remain open.
