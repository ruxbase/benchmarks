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
./ruxbench run --scenario mixed_80_20 --rate 500 --duration 30
./ruxbench compare --baseline <40-hex commit> --candidate <40-hex commit> --runs 3
./ruxbench research -- --help
```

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

## Workload models

Fixed concurrency with a duration, fixed concurrency with a request count, and fixed arrival rate
(open loop, the existing k6 path). Their results are recorded with their model and are not compared
with each other.

## What the results mean

- A response counts as successful only when its status and its body are verified.
- Percentiles come from a log-linear histogram (relative error at most 1.6%) and are reported per
  trial. Repeated trials report the median and range; percentiles are not averaged into a pooled one.
- A missing value is `NOT_MEASURED`, never zero.
- A generator-saturated trial says nothing about server capacity.
- Comparisons with few or unstable repetitions are reported as such, not as regressions or
  improvements.
- Storage results apply only to the disk actually used.

## Safety

Everything runs on synthetic data in a disposable project named `rbsh-<12 hex>`. `cleanup` removes
only resources of projects this tool created. Credentials and database dumps stay in a private cache
(`~/.cache/ruxbench`, or `RUXBENCH_HOME`) and are never part of a result directory.
