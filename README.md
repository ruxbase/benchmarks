# Ruxbase Benchmarks

Independent, bounded, reproducible self-hosted BaaS benchmarks. Ruxbase, Supabase Self-Hosted, Appwrite Self-Hosted and TrailBase are the only ranked platforms. PostgreSQL is an unranked engine reference. PocketBase is excluded.

**Status: engine foundation / not yet competitive-ready.** No published performance results or production certification. This initial package implements the campaign planner, environment checks and a single read-only k6 smoke probe. A deterministic synthetic fixture generator and source-revision lock are also available. A local Ruxbase diagnostic Compose generator and static deployment inventory are available; offline Supabase, Appwrite and TrailBase fixture adapters and a shared point-read diagnostic are available. Ranked deployment, real seeding/auth verification, full CRUD, Realtime, resource capture, pgbench and comparative reports remain pending. Do not present a smoke run as comparative evidence.

## Run

Python 3.10+; k6 must be installed for the smoke probe. Docker Compose is planned for the platform stacks. No Python dependencies.

```sh
python3 bench.py doctor
python3 bench.py plan --mode standard
python3 bench.py plan --mode competitive
python3 -m unittest discover -s tests -v
```

For a manually provisioned **disposable** local API, copy `configs/read-fixture.example.json` outside the repository, edit its origin, path and expected record ID, and set the required ordinary-user token in the shell (never in the fixture). Then:

```sh
python3 bench.py smoke --fixture /path/to/fixture.json --confirm-disposable
```

The read-only probe runs at 10 requests/s for 15 seconds, with a 45-second process deadline. It validates HTTP 200 and the expected record identity, rejects redirects, and writes aggregate-only k6 evidence under `results/`. A nonzero exit is a failure. `--allow-remote-disposable` explicitly enables a remote HTTPS origin; use a dedicated test host, never production. The flag is an operator attestation, not automated proof of isolation. No deployment or seeding is done by the probe.

See [methodology](METHODOLOGY.md), [implementation checklist](STATUS.md), and [agent rules](AGENTS.md). The primary Ruxbase repository's [existing benchmark methodology](https://github.com/AbdullahZaher/ruxbase/blob/main/docs/BENCHMARKS.md) is historical reference only; do not reuse its scores as new competitive results.

## Prepare a common dataset and inspect source pins

```sh
python3 dataset.py generate --profile small --seed 42 --out datasets/generated
python3 dataset.py verify --dir datasets/generated
python3 sources.py list
python3 sources.py verify --platform ruxbase --checkout /path/to/clean/ruxbase
```

The profiles count posts, with one comment per post and 700 additional tenant/user/category records. Use a new output directory per dataset. See [dataset contract](datasets/README.md) and [source lock](configs/sources.lock.json). Source commit/tree verification is implemented; runtime image verification, live deployment validation and seeding are not yet implemented. No platform performance results are implied.

## Prepare a diagnostic deployment

See [Ruxbase deployment](platforms/ruxbase/README.md) and [platform inventory](platforms/README.md). The initial shared comparison budget proposal is 5 CPU / 6 GiB per stack (leaving headroom on the owner's 8-vCPU / 24-GiB test host). This is a provisional resource profile, not a performance result. The Ruxbase generator only prepares files; it never starts Docker itself. Its bootstrap profile is diagnostic only; other official platform deployments and ranked access/seed validation remain pending.

## Competitor fixture adapters and shared workload

- [Supabase fixture export](platforms/supabase/FIXTURE.md)
- [Appwrite fixture export](platforms/appwrite/FIXTURE.md)
- [TrailBase fixture export](platforms/trailbase/FIXTURE.md)
- [Shared point-read diagnostic](workloads/README.md)

Exports are not deployments. The k6 job measures the harness against a local protocol double; no actual BaaS comparison has been executed. Do not publish scores until runtime admission, equivalent access/persistence checks and independent review pass.
