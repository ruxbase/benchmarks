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
| Host capture | Run unchanged. The SUT must exit 2 and the Generator 0 (see Gates) |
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

## Campaigns

One ledger per campaign, on the Generator. The first campaign
(`role-reversal/ledger`) stopped on 2026-12-16 before any load was sent: the
script treated the SUT's expected capture refusal as fatal. It stays recorded as
`STOPPED` and nothing here reads or writes it. The owner authorised a second one,
`campaign-2`, under `~/rb-exec/role-reversal/campaigns/campaign-2/` with its own
ledger and run directories. A further campaign needs a code change.

A campaign runs one revision. `AUTHORIZED_COMMIT` names it, both host checkouts
must be clean at it, cycle a records it and cycle b must match.

## Gates

Fail closed. A gate passes only on positive proof, and `reversal_gate.py` judges
every run on the Generator before anything else may start.

Once per cycle, before any run: `host_admission.py capture` must exit 2 on the
SUT, which is the official refusal, and 0 on the Generator. Any other exit, a
lost connection included, stops. The exit code admits nothing by itself:
`reversal_gate.py receipts` then requires both receipts of this session and
revision, the SUT `BLOCKED` only for `CPU_CAPACITY` and `MEMORY_CAPACITY` and at
or above the 6 CPU / 11 GiB floor, the Generator without issues, and both
passing `diagnostic_pair`. `reversal_gate.py host` confirms on each host that its
receipt describes that host and that it is the expected reversed machine.

Before each run (`run_cycle.sh`): the API listens on the private SUT address
only and nothing listens on 5432; the public address is the SUT's own and refuses
or drops a connection from the operator and from the Generator; the Generator
serves nothing on the API port; neither host runs OpenCode, `k6`, `ping`,
`docker stats` or `docker events`, or a leftover sampler; the running app and
PostgreSQL images are the ones verified during migration.

Before and after each run: `chronyc -c tracking` succeeds on both hosts, reports
a synchronised clock with finite values, and the two error bounds add up to at
most 20 ms.

After each run: every capture, counter, sampler and ping exit status is zero;
every mandatory artifact exists and is non-empty; the samples cover the measured
window; final admission and post-run authorisation are proven; there are no
invalid responses; and the SUT capture and network observation pass the merged
validators. Dropped iterations and slow responses are a result: they are kept and
do not stop the cycle. Anything else does. That includes a single request that
takes longer than the 3 s client timeout, or returns 429 or a 5xx: the workload
counts it as invalid, so it ends the campaign.

A run is claimed in the Generator ledger before load is sent and cleared only by
its gate. The next run needs the previous one cleared, and cycle b needs cycle a
recorded complete, which requires both runs to reconcile. A stop writes `STOPPED`
to the ledger. An interrupted cycle records neither, so later runs are refused
too. Nothing in the harness removes these files. After a stop no further load is
sent, and the fixture post scan and server logs of the runs that did send load
are still collected. Gate results are in `run/<cycle>/gates.log` and the clock
observations in `run/<cycle>/clock-*.txt` on the Generator, both under the
campaign directory. The SUT's own identity check is logged there on the SUT.

An operator interrupt (Ctrl-C, Ctrl-\, `SIGTERM`, `SIGHUP`) sends nothing further
and exits at once. A run already dispatched still finishes on the Generator. The
script then tries to write `STOPPED`, which fails if its output was piped (to
`tee`, say) or it is interrupted a second time. Redirect the output to a file
instead, and confirm `STOPPED` is in the ledger afterwards. If it is missing, run
this on the Generator from the checkout:

```bash
PYTHONPATH=$PWD python3 diagnostics/role_reversal/reversal_gate.py stop --ledger $HOME/rb-exec/role-reversal/campaigns/campaign-2/ledger --reason "operator abort"
```

Either way, run the post scan and collect the server logs by hand.

Not checked by the script: the two `DOCKER-USER` rules, and the database schema
(compared once, during migration). The public probes prove that the API cannot be
reached on the public address, which follows from the private-only listener. They
do not exercise either rule. Before a campaign, and after any reboot or Docker
restart, the owner records them with `sudo iptables -S DOCKER-USER` on the SUT:
the script's rule admitting only the Generator to the API, and the
public-interface drop for new connections that the original SUT also has, which
`provision_new_sut.sh` does not add.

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
4. On the new SUT write `~/rb-exec/original.json` and `~/rb-exec/effective.json` with
   `docker compose config --format json` (without and with the resource
   override). They can contain secrets and stay on that host.
5. On both hosts check out the reviewed commit at
   `~/rb-exec/role-reversal/checkout`. On the Generator install the verified k6
   v2.4.0 binary in `~/.local/bin` and write
   `~/rb-exec/role-reversal/envelope.json` as exactly
   `{"schema":1,"platform":"ruxbase","cpu":5,"memory_bytes":6442450944,"swap_bytes":0}`.
6. Both hosts need `~/rb-exec/trial-inputs/` and the verified dataset in
   `~/rb-data/medium`. Copy from the original deployment to the new SUT whatever
   is missing there: `deployment-20261216/`, `resource-plan-20261216/`,
   `seed-out/` and `admin.env` under `~/rb-exec/`, and the source directory the
   compose file refers to under `~/rb-data/`.

Then, from the operator machine, once per cycle:

```
SUT_SSH=.. GEN_SSH=.. SUT_IP=.. GEN_IP=.. SUT_PUBLIC_IP=.. AUTHORIZED_COMMIT=.. run_cycle.sh a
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
4. Optional, new SUT: `provision_new_sut.sh --rollback --expect-hostname H`
   (removes the rule, slice and group membership; disables Docker; keeps
   packages and volumes).

## Limits

- Swapping roles changes several things at once: the machine under each role,
  CPU count and memory, and the direction of traffic. It isolates no single
  cause and establishes nothing about the provider.
- Earlier observations ran with OpenCode processes, and at times `docker stats`,
  on the hosts.
- Instrumentation is not free. `sample_host.py` samples at 4 Hz; on the earlier
  hosts its own process used about 0.2 to 0.6 CPU-seconds per 40 s on the SUT and
  1.1 to 1.3 on the Generator. On the SUT it also runs two queries per sample in
  a `psql` session inside the PostgreSQL container, so that cost falls inside the
  measured resource budget and is not included in those figures.
- One warm-up and one trial per cycle cannot estimate variance.
- Endpoint identity is not attested; transport is plain HTTP on the private link.
