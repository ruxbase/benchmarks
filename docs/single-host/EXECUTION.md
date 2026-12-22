# Single-host benchmark system: execution checklist and contracts

Source of truth for scope: the owner directive (single-host, `./ruxbench`, profiles quick/standard/extended/research).
Scenario names, profiles, resource profiles and pinned images: `configs/single-host.json`.
All output is diagnostic: `ranked_ready=false`, `production_certified=false`, `PRODUCTION_NO_GO`.

## Rules

- Python 3.10+ standard library only. Go module `loadgen/` standard library only. No new services or second framework.
- Reuse `dataset.py`, `seed_ruxbase.py`, `sources.py`, `resources.py`, `lan_report.py`, `tests/k6-finite-arrival.js` / `workloads/`, where they fit. Do not change their behaviour or the research contract.
- Missing measurement is the string `"NOT_MEASURED"`, never 0.
- Never `docker system prune` or broad cleanup. Only remove resources of the current compose project (`rbsh-<12 hex>`).
- No secrets, tokens, host names, IPs or absolute private paths in any run directory.
- TDD: failing test first. Unit tests need no Docker and no network (`python3 -m unittest discover -s tests`, `go test ./...`).
- No live performance campaign. Disposable correctness checks only.

## Layout and ownership

| Owner | Files |
|---|---|
| Coordinator | `ruxbench`, `singlehost/{__init__,cli,profiles}.py`, `configs/single-host.json`, CI, docs |
| Stack | `singlehost/{source,topology,fixtures,snapshot,runner}.py`, `tests/test_sh_{source,topology,fixtures,snapshot,runner}.py` |
| Loadgen | `loadgen/**`, `extensions/**` |
| Evidence | `singlehost/{sampler,stats,report,charts,dashboard,compare}.py`, `singlehost/assets/**`, `tests/test_sh_{sampler,stats,report,compare}.py` |

## Contract: trial spec (runner → loadgen, JSON on stdin of `loadgen run`)

```json
{"schema":1,"trial_id":"t001-read_one-c10-r1","scenario":"read_one",
 "model":"duration","concurrency":10,"duration_ms":5000,"requests":0,
 "warmup_ms":2000,"seed":42,"timeout_ms":10000,"base_url":"http://app:8090",
 "post_count":10000,"fixture_seed":42,"users_file":"/secrets/users.json",
 "options":{}}
```

`users_file` is the `users.local.json` written by `seed_ruxbase.seed`: `{user_id: {"email","password"}}`.
`options` may carry `admin_email`/`admin_password` only for `loadgen prepare` and `loadgen check`, never for `run`.

`loadgen` subcommands: `list` (JSON array of implemented scenario names), `prepare` (stdin spec, `options.scenarios`; creates the `sh_*` collections and records the scenarios need, idempotent per fresh database, untimed), `check` (stdin spec, `options.scenarios`; authorization positive/negative probes and semantic probes, untimed; JSON `{"status":"PASS"|"FAIL","checks":{name:{"status","detail"}}}`, exit 1 on FAIL), `run` (one trial).

## Contract: trial result (loadgen → runner, one JSON object on stdout)

```json
{"schema":1,"trial_id":"...","scenario":"...","model":"duration","concurrency":10,
 "started_unix_ms":0,"ended_unix_ms":0,"elapsed_ns":0,
 "attempted":0,"completed":0,"successful":0,"valid_ops":0,
 "http_errors":0,"timeouts":0,"transport_errors":0,"semantic_failures":0,
 "incorrect_bodies":0,"unexpected_authz":0,"dropped":0,
 "status_counts":{"200":0},
 "latency":{"count":0,"min_us":0,"max_us":0,"mean_us":0,"p50_us":0,"p90_us":0,"p95_us":0,"p99_us":0,"p999_us":null},
 "histogram":{"scheme":"loghist-v1","sub_bits":6,"buckets":[[0,0]]},
 "generator":{"cpu_us":0,"workers":10},
 "capacity_exhausted":false,"error_samples":[]}
```

- `valid_ops`: status as expected AND body verified. An HTTP 200 with a wrong body is `incorrect_bodies`, never successful.
- `successful` = `valid_ops` (kept separate from `completed`, which counts any response received).
- Latency covers valid operations only. `p999_us` is null below 10000 samples. With count 0 all latency fields are null.
- `loghist-v1`: values in microseconds; below 64 exact; above, 64 linear sub-buckets per power of two (relative error <= 1.6%). A percentile is the upper bound of its bucket.
- Realtime adds `"realtime":{"clients","connected","subscribe_latency":{latency},"events","expected","delivered","missing","duplicates","unexpected","reconnects","recovered","backlog_max"}`; `latency` is delivery latency.
- A JS or Go extension capability the engine does not offer makes `check` report that scenario `UNSUPPORTED` with the reason; the runner records it and does not time it.

## Contract: run directory

```
<output>/manifest.json environment.json measurements.jsonl resources.jsonl validation.json
         summary.json results.csv report.md report.html charts/*.svg SHA256SUMS
```

- `manifest.json`: `{"schema":1,"run_id","profile","status":"COMPLETE"|"INCOMPLETE","ranked_ready":false,"production_certified":false,"workload_contract":"single-host-v1","source":{"revision","tree"},"dataset":{"posts","seed","fixture_digest","snapshot_digest"},"resource_profile":{...},"plan":{...},"timings":{"build_seconds","provision_seconds","measured_seconds","total_seconds","snapshot_reused":bool}}`.
- `environment.json`: `{"arch","kernel_release","docker_version","cpus","memory_bytes","disk_type":"HDD"|"SSD"|"NVMe"|"UNKNOWN","emulated":false,"images":{service:image_id},"limits":{service:{cpus,memory_bytes,swap_bytes,verified:bool}},"postgres_version"}`.
- `measurements.jsonl`: one trial result per line plus `"repetition"`, `"order"`, `"status":"VALID"|"INVALID"|"FAILED"|"UNSUPPORTED"|"TIMEOUT"`, `"reasons":[...]`, `"warmup":"read_only"`, `"restored":bool`, and for compare runs `"arm":"baseline"|"candidate"`, `"revision"`.
- `resources.jsonl`: one line per trial: `{"trial_id","window":{"start_unix_ms","end_unix_ms"},"services":{"app"|"postgres"|"loadgen":{"cpu_us","cpu_throttled_us","memory_current_max","memory_peak","anon_max","file_max","io_read_bytes","io_write_bytes"}},"postgres":{"wal_bytes","checkpoints","database_bytes","active_connections_max","replication_lag_bytes_max"},"host":{"steal_us"},"cpu_us_per_valid_op","generator_saturated":bool|"NOT_MEASURED","samples":n}`. Any unavailable leaf is `"NOT_MEASURED"`.
- `validation.json`: `{"status":"PASS"|"FAIL","checks":{...}}`.
- `SHA256SUMS`: every other file in the directory, `sha256sum` format.

## Phases

- [ ] P00 inspect, contracts
- [ ] P01 CLI, config validation, plan, budget refusal
- [ ] P02 source checkout, compose topology, limit verification, owned cleanup
- [ ] P03 loadgen: duration and count models, histogram, semantic validation; rate model via existing k6 open-loop path
- [ ] P04 fixtures, manifests, snapshot cache, per-trial reset
- [ ] P05 quick workloads
- [ ] P06 standard workloads
- [ ] P07 aligned resource sampling
- [ ] P08 JSON, CSV, Markdown, HTML, SVG, verify
- [ ] P09 extended adapters including realtime and extensions
- [ ] P10 compare
- [ ] P11 independent review
- [ ] P12 bounded integration checks, PR, live-validation proposal
