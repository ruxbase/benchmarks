# Ruxbase Benchmarks

Independent, bounded, reproducible self-hosted BaaS benchmarks. Ruxbase, Supabase Self-Hosted, Appwrite Self-Hosted and TrailBase are the only ranked platforms. PostgreSQL is an unranked engine reference. PocketBase is excluded.

**Status: diagnostic integration / not competitive-ready.** No published performance results or production certification. The planner, source lock, canonical datasets, deployment inventory, platform fixture adapters, bounded point-read/query/mixed diagnostics, authentication probes, resource sampler, raw PostgreSQL reference and JSON/CSV reports are implemented to the extent described in [STATUS.md](STATUS.md). Do not present diagnostic runs as comparative evidence.

## Run

Python 3.10+; k6 must be installed for the smoke probe. Docker Compose is required for the containerized diagnostics. No Python dependencies.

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

The profiles count posts, with one comment per post and 700 additional tenant/user/category records. Use a new output directory per dataset. See [dataset contract](datasets/README.md) and [source lock](configs/sources.lock.json). Source commit/tree verification is implemented; complete runtime image admission and matched topology verification remain pending. See the platform-specific evidence in STATUS.md. No platform performance results are implied.

## Prepare a diagnostic deployment

See [Ruxbase deployment](platforms/ruxbase/README.md) and [platform inventory](platforms/README.md). The initial shared comparison budget proposal is 5 CPU / 6 GiB per stack (leaving headroom on the owner's 8-vCPU / 24-GiB test host). This is a provisional resource profile, not a performance result. The Ruxbase generator only prepares files; it never starts Docker itself. Its bootstrap profile is diagnostic only; other official platform deployments and ranked access/seed validation remain pending.

### Ruxbase diagnostic seeding

See the [local seeding procedure](platforms/ruxbase/README.md#diagnostic-fixture-seeding). It requires a fresh receipt-bound Linux Docker stack, verified fixture, manually enabled batch API and a disposable confirmation. It is deliberately not ranked-ready. Do not use the private credentials as report artifacts.

## Platform diagnostics and shared workload

- [Ruxbase live seed and authorization](platforms/ruxbase/LIVE_CI.md) and [CRUD, protected storage and SSE](platforms/ruxbase/LIVE_FEATURES.md)
- [Supabase fixture export](platforms/supabase/FIXTURE.md) and [live core](platforms/supabase/LIVE_CORE.md)
- [Appwrite fixture export](platforms/appwrite/FIXTURE.md) and [live adapter prerequisites](platforms/appwrite/LIVE.md)
- [TrailBase fixture export and live diagnostic](platforms/trailbase/FIXTURE.md)
- [Read, query and mixed workloads](workloads/README.md), [authentication and reporting](workloads/AUTH_REPORT.md), [quick campaign](workloads/CAMPAIGN.md)
- [Resource telemetry](workloads/RESOURCES.md) and [unranked PostgreSQL reference](platforms/postgresql/REFERENCE.md)

Run only on dedicated disposable hosts. CI exercises real platform subsets and a separate k6 protocol double; it does not establish comparable performance, whole-stack resource parity, or production readiness. The quick diagnostic cap remains 300 seconds; the complete competitive measurement cap remains 120 minutes, with setup recorded separately. No long qualification campaigns or engine changes.

Phase 02 unified diagnostic evidence is complete for the tested tree (see [closure record](workloads/PHASE02_CLOSURE.md)); formal independent/owner review remains open. Phase 03 admission begins with pinned default Supabase source topology verification, not competitive measurements.
