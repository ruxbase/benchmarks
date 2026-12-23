# Single-host diagnostic benchmarks

One Linux host (amd64 or arm64) runs Ruxbase, PostgreSQL and the load generator in an isolated Docker
Compose project. No second host, SSH, VLAN, or host-installed Go or PostgreSQL. Results are
**diagnostic**: `ranked_ready=false`, `production_certified=false`, `PRODUCTION_NO_GO`.

## Requirements

Linux with cgroup v2, Docker Engine with Compose v2, Python 3.10+, git, and for the `standard`
resource profile 7 CPUs and 8 GiB of container limits plus free host headroom. On macOS or Docker
Desktop the stack can run for correctness checks only: cgroup metrics are `NOT_MEASURED`.

## Commands

```sh
./ruxbench doctor
./ruxbench plan --profile quick
./ruxbench quick
./ruxbench standard
./ruxbench report            # regenerate the newest run's reports
./ruxbench verify            # check hashes and consistency of the newest run
./ruxbench cleanup --dry-run
./ruxbench cleanup
```

Selected workloads:

```sh
./ruxbench run --scenario sort --scenario expand --dataset 25000 --concurrency 10,100 --duration 10
./ruxbench run --scenario read_one --requests 5000 --max-measured-seconds 600
./ruxbench run --scenario read_one --rate 500 --duration 30
./ruxbench run --scenario mixed_80_20 --rate 10 --duration 15
./ruxbench compare --profile standard --baseline <40-hex commit> --candidate <40-hex commit> --runs 3
./ruxbench research -- --help
```

## Dataset cache and seeding

```sh
./ruxbench seed --dataset 10000 --mode auto     # also native, fast, cached
./ruxbench cache list
./ruxbench cache inspect --dataset 10000
./ruxbench cache verify
./ruxbench cache prune --dry-run                # --apply deletes only damaged or unfinished entries
./ruxbench cache invalidate --key <key>         # --apply discards that dataset so it is reseeded
```

Data is cached under `$RUXBENCH_HOME` (default `~/.cache/ruxbench`) and restored for every run.
`--mode auto` restores a verified cached dataset; otherwise it seeds, using `fast` only for an
engine whose contract fingerprint is listed in `fast_seed_contracts`, and never starts a native
seed above 25,000 posts by itself. `--mode cached` never seeds. `--workers` and `--batch-size` set
the seeding concurrency. Progress is printed to stderr. A comparison always uses one mode for both
revisions. Cached dumps and credentials are private; never publish or commit them.

`./ruxbench research -- <args>` passes everything after `--` unchanged to the existing research path
(`competitive_runner.py`), which keeps its own admission requirements.

`report` rebuilds the derived files only. When `manifest.json`, `environment.json`, `validation.json`,
`measurements.jsonl` or `resources.jsonl` no longer match `SHA256SUMS`, it refuses and leaves the
checksums as they are. A trial marked `VALID` although its resources show a saturated load generator
or excessive host steal does not verify. Wall time per phase is in `manifest.json` and `report.md`;
report and cleanup times are in `<run directory>.timing.json`, which is outside `SHA256SUMS`, is not
checked by `verify` and must be copied along with the run directory. `verify` exits with 1 when files are damaged or inconsistent, when the recorded
trials are not the planned ones, and when the run itself was incomplete or invalid. Problems of the
last kind start with `run outcome:`. Checksums detect accidental or careless changes; they are not a
signature, so they cannot stop someone who rewrites both the files and `SHA256SUMS`.

Scenario names, profiles, resource limits and pinned images are in
[`configs/single-host.json`](../../configs/single-host.json). Contracts between the parts are in
[EXECUTION.md](EXECUTION.md).

## Profiles

| Profile | Dataset (posts) | Concurrency | Seconds × runs | Trials | Measured |
|---|---|---|---|---|---|
| quick | 10,000 | 10, 50, 100 | 5 × 1 | 12 | 60 s |
| standard | 100,000 (200,700 rows) | 10, 50, 200 | 8 × 3 | 72 | 576 s |
| extended / run | selectable | selectable | selectable | as selected | within `--max-measured-seconds` |

Measured time excludes image build, provisioning, snapshot restore and warm-up, which are reported
separately. A plan above its budget is refused, never trimmed.

### Comparing two revisions

A comparison needs at least 3 runs per revision for a verdict. `compare` does not raise the profile's
measured cap: both revisions together must fit in it. `quick` has room for only 2 runs, so use
`--profile standard --runs 3` as above, or choose the workload yourself with `--profile extended` and
set the budget with `--max-measured-seconds` (at most 7,200) for more runs:

```sh
./ruxbench compare --profile extended --scenario read_one --scenario list --concurrency 10,50 --duration 10 --runs 10 --max-measured-seconds 1800 --baseline <40-hex commit> --candidate <40-hex commit>
```

## Workload models

Fixed concurrency with a duration, fixed concurrency with a request count, and fixed arrival rate
(open loop, the existing k6 path). Their results are recorded with their model and are not compared
with each other.

The fixed arrival rate model keeps the limits of the k6 path. Anything else is refused:

| Scenario | `--rate` (per second) | `--duration` |
|---|---|---|
| `read_one` | 10, 100, 250, 500, 1000, 2500 or 5000 | 10 to 45 seconds |
| `mixed_80_20` | 10 only | 10 to 15 seconds |

It needs a dataset of 10,000 or 100,000 posts and takes one concurrency value at most. Leave
`--concurrency` out: arrivals decide how many requests are in flight, and the recorded value is the
number of virtual users that k6 preallocates for the rate. This model has no warm-up.

### Closed loop and coordinated omission

The duration and request count models are closed loops: each client sends its next request only after
the previous answer. While the server stalls, the requests that would have arrived are never sent, so
p95 and p99 look better than independent users would see. This is called coordinated omission, and the
results are not corrected for it. Use `--rate` to see latency under a fixed arrival rate.

Realtime publishes at a fixed event rate, so realtime and `--rate` throughput is bounded by the offered
rate (`throughput_kind` is `offered_bound`). It is not capacity and is left out of the throughput and
scalability charts.

## What the results mean

- A response counts as successful only when its status and its body are verified.
- Percentiles come from a log-linear histogram (relative error at most 1.6%) and are reported per
  trial. Repeated trials report the median and range; percentiles are not averaged into a pooled one.
- Every p99 is shown with its number of latency samples; for repeated trials, the smallest number.
- Every trial row in `results.csv` and `report.html` shows whether it started from a freshly restored
  database (`restored`) and which warm-up it had (`warmup`).
- A missing value is `NOT_MEASURED`, never zero.
- A generator-saturated trial says nothing about server capacity.
- Comparisons with few or unstable repetitions are reported as such, not as regressions or
  improvements.
- Storage results apply only to the disk actually used.

A trial's generator opens its connections inside the timed window, so each worker's first request
includes a TCP connect. With few operations at high concurrency this can affect p99.

### Resource figures

The warm-up finishes first. One synchronous sample is then taken right before the generator starts and
one right after it ends. CPU, throttling, IO, WAL, checkpoint and steal figures are the difference
between these two samples; nothing is interpolated. Memory and connection maxima use all samples from
the first to the last.

These figures therefore cover slightly more than the generator's timed window: idle time on both
sides, the generator's start-up requests and realtime subscriptions, and after the window its
read-back of a sample of its writes or its one second wait for duplicate realtime events. With `--rate` they also include starting k6 and its checks before and
after the load. `sampling_padding_ms` in `results.csv` gives the extra time of each trial;
`resources.jsonl` records both the window and the sampled interval.

Sampling overhead is included in the results. About once per second a `psql` process queries the
measured database from inside the PostgreSQL container, and its cost is charged to PostgreSQL.

### Known engine behaviour: the 2 second write wait

After a create, update or delete commits, Ruxbase holds the response until the write's realtime journal
row is released, for at most 2 s. With no realtime client connected, an unfinished transaction with a
lower id (mostly the engine's own request-log insert) can make it wait the full 2 s. Any client can hit
this. The harness leaves it in place. At concurrency 1 it can dominate write throughput and mean latency
while p50 to p99 do not show it; check `slow_ops_1500ms` in `results.csv`.

## Safety

Everything runs on synthetic data in a disposable project named `rbsh-<12 hex>`. `cleanup` removes
only resources of projects this tool created. Credentials and database dumps stay in a private cache
(`~/.cache/ruxbench`, or `RUXBENCH_HOME`) and are never part of a result directory.
