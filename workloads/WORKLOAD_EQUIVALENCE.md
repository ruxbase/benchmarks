# Phase 03D.1 — Workload equivalence gap ledger

Do not confuse a green diagnostic workflow with competitive workload equivalence. Phase 02 evidence is historical, hosted and independently unapproved. Phase 03A/B/C added runtime/topology/resource tooling, not native equal-load admission on two VPS hosts. The ledger covers all 32 cells (4 platforms x B01–B08), PostgreSQL remains separate. No ranked cells are enabled.

| Scenario | Required next technical evidence |
|---|---|
| B01 | Strict tenant/owner create/delete policy and equivalent timed lifecycle. Appwrite accepted spoofed metadata/ACL; remain NOT_EQUIVALENT, no privileged workaround. |
| B02 | Strict owner update and immutable-field/ACL guard, same fixture and mix, independent persistence/restoration. Appwrite remains NOT_EQUIVALENT. TrailBase empty ACK vs full-record response: separate latency cohort or common verified workflow metric after review, never mix raw PATCH latency. |
| B03 | Same 100k fixture, ordered pagination and logical traversal, comparable indexes and measured query plans; not native JOIN equivalence. |
| B04 | Same ordinary account workflow, separate login/token/read measurements; include native session/JWT overhead and cleanup. |
| B05 | Ordinary owner producer and subscriber pair reconciliation. Appwrite scoped setup-key producer is NOT_EQUIVALENT; no admin-based competitive result. |
| B06 | Actual aligned full-stack resource sampling on native runtimes, effective parent budget and generator telemetry. Protocol-double evidence is not native. |
| B07 | All attempts and exact offered/valid/invalid/dropped counts, same fixture, profile and independent generator; no extrapolation. Appwrite 500 RPS failure remains evidence, not N/A. |
| B08 | Same bytes, access policy, verified upload/download and deletion; equivalent workflow latency, native transport overhead separately disclosed. |

## Generate the diagnostic-only ledger

Use the original Phase 02 unified report from artifact 16691704387 (report.json SHA-256 eed23799ee329252fcc191fadf7d346e6c0d5f2f163e205dc7660b5ae0273d49), or a newly produced complete same-run Phase 02 report. Keep the original verified ZIP separately. The checker validates shape, common identity and evidence hashes, not artifact authenticity or raw evidence independently. Review provenance before use.

```sh
python3 equivalence.py --diagnostic-report /tmp/phase02/report.json --out /tmp/rb-equivalence
```

Exit 0 means the gap ledger was generated, never that the workloads are approved. Exit 2 rejects incomplete/mixed evidence. JSON and CSV remain non-ranking. The fixed blocker inventory is a proposal for bounded review, not a final owner acceptance. Do not remove blockers based on smoke success. No changes to workloads or security policies in this step.

## PR #49 retained diagnostic history

Exact candidate 9f1634c48bd40e1107623a287ec34cd76a16b371, merged 7930cf15705b3da67e1953af8e31d2319ebbb6c7, latest CI 12/12. Ordinary Appwrite run 49243799115 attempt 1 job 151496527417: INVALID_EVIDENCE at 500 RPS, reported 4101 valid + 901 dropped = 5002 offers, not accepted. Attempt 2 job 151500825295: strict INCOMPLETE, 1344 valid, 2205 invalid (1277 timeout, 928 HTTP 5xx), 1452 dropped; lower steps and post-limit 10 RPS pass; separate OBSERVED_AVAILABILITY_FAILURE evidence only. Shared envelope job 151496526925: LIMIT_OBSERVED, 4099 valid / 901 dropped. No 500 RPS PASS. Keep all attempts.

Next bounded work: 03D.2 strict authorization and comparable ordinary-user semantics; 03D.3 aligned native resource measurements and exact common fixture/workflow admission. Final independent review and owner decision 03E. Actual VPS/generator not run. Competitive 120-minute cap unchanged.

Phase 03D.1 verified: PR #50 merged 5b05b7de1d4c7e03dce3d0318683efa1e982fada, candidate 115c0ceb550d724e4ec7ceca8e2b2899bbb583ea, 9/9 CI. Phase 03D.2a candidate: full official Supabase Envoy gateway ordinary owner/peer/foreign/anonymous policy matrix, four unauthorized content updates and four immutable-field changes, independently verified exact targeted state after each mutation and full fixture before/after; owner title update/peer read/ordinary restore. Four isolated repeated CRUD lifecycles via gateway, same existing fixture policy (no canonical create/delete grant). Hosted only, unchanged 900s full diagnostic cap, five regressions. Actual CI pending, no timed mixed gateway parity or rank admission claimed. Appwrite B01/B02/B05 non-equivalence remains; TrailBase response contract differs. No engine or security-policy weakening, no VPS or competitive execution.

Phase 03D.2a verified: PR #51 merged 2aa231fda8c446bd76eb2b930353f6ee14941f93, candidate 6b6434536416b25b2c7bd0ef315e4ac1b1b0fe3d, 10/10 CI; full gateway run 49248723232 job 151513101580 artifact 16732597339, strict policy PASS (8 denied mutations, 4 immutable, 11 independent snapshots, restored true), four CRUD lifecycles PASS. Phase 03D.2b candidate: repeat actual 80/20 timed mixed via explicit full Envoy gateway on existing 4000-post fixture, three 10 RPS x10s trials, 20 distinct owner updates each, disjoint reads, complete canonical scan before campaign and after each round, exact plan/summary binding, 180s mixed and existing 900s full diagnostic caps. Direct REST unchanged; gateway mixed receipt marker and fixed route fail closed. Full-record HTTP ACK and empty ACK/untimed readback remain separate latency cohorts; no pooled PATCH latency or claim of equal verified workflow timing. Appwrite B01/B02/B05 remains NOT_EQUIVALENT, no privilege workaround. Four regressions, fresh CI required. No actual VPS, rank or engine changes.

Phase 03D.2b verified: PR #52 merged 33ce829fcfe2f17b28cebc615471bafeab968617, candidate b7fd5c967c17c4a7a04fb17bcab30ebb1f66bc15, 10/10 CI. Real k6 finite schedule run 49252382788 job 151525431302: 100/100 idle offers, forced drops 99 iterations + 4901 dropped = 5000 exact; Appwrite run 49252382629 job 151525430649 4256 valid + 744 dropped = 5000 at 500 RPS, LIMIT_OBSERVED, highest tested pass 100. Historical failures preserved. Phase 03D.3a candidate: hosted actual whole-stack parent cgroup-v2 aligned CPU usage deltas and memory.current samples for existing k6 read/query/mixed/ladder on four stacks under shared 3 CPU/6GiB/swap0. Bind verified pre-workload service generations; verify parent membership and limits every sample; 1s sampling, minimum 70% nominal window coverage, reject gaps/clock jumps/counter reset/OOM/swap; retain raw hashed JSON and summaries, no secrets. Existing shared-envelope workflows triggered. B01/B04/B05/B08 alignment, disk/network, exact common fixture, actual VPS/remote generator and final independent review remain open. Four new unit tests, fresh CI required. No ranked execution or engine change.
