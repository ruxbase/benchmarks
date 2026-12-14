# Phase 03C.1 — Host preflight (operator-owned, not competitive admission)

The proposed whole-stack limit remains 5 CPU / 6 GiB / zero swap. The 3 CPU / 6 GiB hosted diagnostic is not a VPS benchmark. This first tool is read-only, requires Linux and an explicit disposable confirmation, and does not stop services, change firewall rules, create cgroups, or install software. Run on the actual intended SUT and separate generator using the same exact clean benchmark checkout. Do not run on a production host. No privileged credentials are collected. Host owner must independently verify dedicated use, correct data/volume filesystem, root/daemon visibility, no competing work and absence of services that can interfere. Docker inspection is local and read-only; lack of access is INCOMPLETE.

## Proposed preflight limits (owner review required)

SUT: >=8 effective CPU, >=12 GiB effective memory, >=8 GiB available, >=40 GiB free on selected data filesystem. Generator: >=4 effective CPU, >=8 GiB memory, >=4 GiB available, >=10 GiB free, k6 2.4.0. Both: x86_64, cgroup v2, no active swap or Docker containers, clean checkout, six 5-second passive intervals over 30 seconds; every interval busy <=20%, steal <=2%, iowait <=5%. These are proposed conservative gates, not performance targets. Host-level counters do not prove exclusivity; available memory is the minimum of host MemAvailable and finite ancestor memory.max minus memory.current at each sample, not a service allocation. No network or active capacity probe in this phase. Docker daemon storage filesystem must be separately verified if different from selected data filesystem.

## Operator commands (after merged candidate; do not run until owner confirms disposable host)

Generate a fresh session nonce once and share the same value across both hosts (not a credential):

```sh
python3 -c 'import secrets; print(secrets.token_hex(16))'
```

From the same exact clean benchmark checkout on each host, replace NONCE and DATA_DIR with the shared value and existing intended data directory. Start both commands approximately together:

```sh
python3 host_admission.py capture --role sut --nonce NONCE --data-dir DATA_DIR --out /tmp/rb-sut-preflight.json --confirm-disposable
python3 host_admission.py capture --role generator --nonce NONCE --data-dir DATA_DIR --out /tmp/rb-generator-preflight.json --confirm-disposable
```

Each output is private, exclusive-create. Exit 2 = BLOCKED/INCOMPLETE; retain failures and do not silently rerun. Transfer the two receipts through a secure operator channel and validate within 15 minutes:

```sh
python3 host_admission.py pair --sut /tmp/rb-sut-preflight.json --generator /tmp/rb-generator-preflight.json --out /tmp/rb-host-pair.json
```

The pair checker validates same revision/tree/session/profile, distinct nonce-scoped OS and boot fingerprints, time windows within 120 seconds, and recomputes thresholds. It does not prove physical-host separation, authenticated evidence, private network route, synchronized clocks, tool binary attestation, generator headroom under load or ongoing exclusivity. Never treat exit 0 as authorization. All receipts remain ranked_ready=false. Next: bounded private link and generator capacity validation, actual VPS 5 CPU/6 GiB envelope and independent owner review. No competitive campaign yet.

Phase 03C.1 verified: PR #47 merged 8d2c0e1985c515186682c1af7ecbe60b2e8f616b, candidate 326159d80e60171b3e300e65369a7a849d6b47c2, 10/10 CI; host preflight run 49227167912 job 151442231273 artifact 16722414815, five unit tests PASS; 30s six samples, 4 effective CPUs and 3221221376 bytes swap correctly BLOCKED (CPU_CAPACITY, SWAP_ENABLED_OR_UNKNOWN). No actual VPS admission. Phase 03C.2 candidate adds explicit private IPv4 peer/source route, ephemeral key, bounded synthetic 1KiB HTTP target, 20 latency probes and k6 100/1000/5000 RPS x10s with exact counters and sampled generator headroom; hosted loopback only 100/500 RPS, no independent generator claim. Actual two-host receipts and cross-receipt review pending. Five regressions; fresh CI required. See workloads/LINK_ADMISSION.md. No engine changes, no competitive execution or cap changes.
