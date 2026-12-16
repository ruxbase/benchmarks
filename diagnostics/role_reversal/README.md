# VPS role-reversal diagnostic (`ROLE_REVERSAL_DIAGNOSTIC_ONLY`)

One bounded experiment: does Ruxbase with PostgreSQL behave differently when the
two benchmark hosts swap roles? The original Generator becomes the SUT and the
original SUT becomes the Generator. Every receipt says `ranked_ready=false`.
Nothing here is competitive evidence, and no official contract is edited.

## Why a separate path

The new SUT has 6 vCPUs and about 11.7 GiB. The official SUT floors are 8 CPUs
and 12 GiB, so **official Host Pair Admission refuses it on both counts**
(`CPU_CAPACITY`, `MEMORY_CAPACITY`). The refusal is recorded, not worked around:
`run_cycle.sh` runs the official `host_admission.py pair` and saves its answer,
and each receipt carries the refusal. The exploratory path cannot be used either,
because it requires each host to keep its historical role.

| Official check | Here |
| --- | --- |
| Host Pair Admission | Same checks, except the two SUT capacity codes. Floor: 6 CPUs, 11 GiB |
| Historical host identity | Required in the reversed roles |
| Link Admission | Preserved failed receipts, recorded as `FAILED_RECORDED_NOT_A_PASS`. Not retried. They describe the original direction of traffic |
| `vps_envelope.capture` | Not called, since it re-applies the official floors. Same model-delta check, snapshot, sampler and continuity comparison |
| Workload, scheduler, accounting | `read_bench.run` and `workloads/point-read.js`, unchanged |
| Fixture, envelope, resource, network validators | Merged exploratory validators, unchanged |

## Authorised load

Four runs of 10 s at 100 RPS, Ruxbase point reads, 1000 maximum VUs, each run
once and in order (a one-shot ledger on the Generator):

| Cycle | Run | Preallocated VUs |
| --- | --- | --- |
| a | warm-up, trial | 10, 10 |
| b | warm-up, trial | 10, 100 |

Each cycle starts with the containers removed (volumes kept), so both trials
follow the same restart and warm-up. Warm-ups are recorded and never pooled.

## Gates

A performance failure (dropped iterations, slow responses) is a result and is
kept. These stop the experiment: a refused host or session check, a public or
unexpected listener, leftover processes, a clock bound above 20 ms, a changed
fixture, an invalid response, or evidence that does not reconcile.

## Setup (once, before the first cycle)

1. Owner runs `provision_new_sut.sh` with sudo on the new SUT. It installs the
   original SUT's Docker package versions, the resource slice (same file, same
   SHA-256), a `DOCKER-USER` rule admitting only the Generator to the API, and
   adds `admin` to the `docker` group (root-equivalent, as on the original SUT).
   The slice lives in `/run` and is lost on reboot, as on the original.
2. Migrate the database by copying the stopped volumes, not by reseeding: stop
   the original deployment with `docker compose down` (never `-v`), copy the
   `pgdata` and `appdata` volumes, and require identical per-file SHA-256
   manifests on both sides. Same image digest and architecture on both hosts.
3. Move the app image with `docker save` / `docker load`, keeping its image ID.
   The only deployment change is the published address of the API.
4. On the new SUT write `original.json` and `effective.json` with
   `docker compose config --format json` (without and with the resource
   override). They can contain secrets and stay on that host.
5. On both hosts check out the reviewed commit at
   `~/rb-exec/role-reversal/checkout`. On the Generator install the verified k6
   v2.4.0 binary in `~/.local/bin` and write `~/rb-exec/role-reversal/envelope.json`.

Then, from the operator machine, once per cycle:

```
SUT_SSH=.. GEN_SSH=.. SUT_IP=.. GEN_IP=.. SUT_PUBLIC_IP=.. run_cycle.sh a
```

## Rollback

Nothing on the original SUT is deleted: its containers are removed with
`docker compose down`, its volumes, images and files stay.

1. New SUT: `docker compose down` (no `-v`).
2. Original SUT: `docker compose ... up -d --no-build --pull never` with the
   unchanged files. Before the experiment, record `docker compose config
   --hash='*'` and confirm it matches the running containers'
   `com.docker.compose.config-hash` labels, so the same containers come back.
3. Verify health and run `fixture_scan.py pre` against the original address.
4. Optional, new SUT: `provision_new_sut.sh --rollback` (removes the rule, slice
   and group membership; disables Docker; keeps packages and volumes).

## Limits

- Swapping roles changes several things at once: the machine under each role,
  CPU count and memory, and the direction of traffic. It isolates no single
  cause and establishes nothing about the provider.
- Earlier observations ran with OpenCode processes, and at times `docker stats`,
  on the hosts.
- One warm-up and one trial per cycle cannot estimate variance.
- Endpoint identity is not attested; transport is plain HTTP on the private link.
