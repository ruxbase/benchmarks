# Implementation status

Evidence below refers to the exact historical candidates and runs, not a fresh certification of the integrated tree.

| Stage | State |
|---|---|
| 01 Foundation | PR #1 merged; CI passed |
| 02A Engine fixtures and source pins | PR #2 merged; post-merge CI 49087903725 passed |
| 02B Platform adapters | PR #3, #4, #5, #12 merged to main. Ruxbase real seed passed (49090883170). Supabase actual db/auth/rest subset passed (49092499037). PR #6 contains PR #11 (actual TrailBase binary/SQLite auth/read/query, 49093637654 PASS) and PR #13 (Appwrite adapter, 6/6 CI PASS; official installer PR #15 run 49111437667 DIAGNOSTIC_PASS: 1,100 rows, two ordinary logins, eight ordered queries, both sessions closed, cleanup PASS; merged at 70be0421a42cc12bb1f11e3fa2cdc7be11174afe; 14/14 candidate CI). Runtime image digest admission, full topology and matched budgets remain pending |
| 02C Workloads and evidence | PR #7 merged to main; PG18/pgbench and resources diagnostic passed (49090302491). PR #6 includes PR #8 and #10: read/query, bounded Ruxbase/Supabase mixed update, one-shot login for Ruxbase/Supabase, shared Appwrite/TrailBase adapters in PR #16 (stacked base; final CI/owner review required), JSON/CSV report and quick diagnostic orchestration; protocol-double CI passed. PR #17 owner-update contract passed 14/14 CI (49113568051: 9 denials, 1 persisted/restored); merged into PR #16 by owner. PR #18 actual TrailBase mixed passed 14/14 CI (49114167077: 101 valid, zero invalid/dropped, 20 persisted/restored, 20,700 restored rows); not yet merged. PR #19 actual Appwrite contract run 49115007239 established NOT_EQUIVALENT (four protected field/ACL mutations persisted, canonical data unchanged); native mixed excluded pending reviewed equivalent contract. Full equivalent create/delete, auth load, realtime/storage load, aligned resource capture merged in PR #14 (13/13 CI PASS; run 49096107172 captured 3/2/2 in-window samples); full competitive orchestration pending |
| 03 Validation | Historical diagnostics passed as above. PR #6 integrated into main at 01f5c3aef3bd7dc293bc44fbbec23629e660a371; 11/11 candidate workflows and 4/4 post-merge workflows passed. Independent review remains required for comparative results. Full official topology admission (including Supabase), runtime digests, strict RLS mode and matched workload verification remain open |
| 04 Competitive execution | NOT RUN; dedicated SUT and independent generator required |
| 05 Publication | NOT RUN; no performance claims |

PR #6 integration reconciles main and the competitor branch without discarding either side's changes. Historical PR #9 passed actual Ruxbase CRUD/protected storage and 6/6 SSE deliveries (49092363350), but was merged into the PR #4 branch after its main merge; its exact four-file delta is restored in this candidate, with source commit a0e395c1d58d3a8b13caef46f6b75698664633f0 and historical merge 4f990ab7b10ff42ee1ec260b4f455f4384671759. Integrated CI passed for the PR #6 tree.

Next: verify TrailBase SSE sequence correction, finish equivalent workload/runtime admission. Appwrite startup and basic diagnostic integration closed; no claim of competitive readiness. No engine edits, production traffic or long qualification campaigns. Do not rank unavailable/unverified scenarios.

TrailBase native realtime candidate: 3 subscribers, 4 acknowledged updates, 6 expected pairs, sequence and tenant checks, 2 forbidden subscription probes, restore and full independent scan; run 49116186359 reached reconciliation with 6/6 update frames, 4/4 persisted mutations and 2/2 restores, but sequence assertion failed. Pinned source establishes initial ping consumes sequence 0. First data sequence corrected to 1; run 49117393527 passed all 14 candidate workflows, 6/6 exact pairs, no gaps/duplicates/leaks, 20,700 restored rows. PR #20 not yet merged.

Supabase Realtime candidate adds official realtime service to diagnostic subset, native Phoenix v1, three ordinary subscribers plus anonymous observer, six expected pairs, restore and independent scan. CI pending; not ranked or full topology.
