# Seeding and dataset cache

Single source of truth for this work: root causes, frozen interfaces and the checklist.

## Root causes of slow seeding

| Cause | Status |
|---|---|
| One batch in flight, 25 records per batch (`seed_ruxbase.BATCH`) | Confirmed in code |
| New HTTP connection per request (`seed_ruxbase.Client`) | Confirmed in code; share of time unmeasured |
| Every row read back with offset pagination after each table (`verify_table`) | Confirmed in code; share unmeasured |
| Per-record engine validation, rules and writes; commit per batch on the VPS disk | Hypothesis |
| Snapshot keyed by engine revision, so each revision seeds again | Confirmed in code |

Observed on the 8 vCPU VPS: 750 s to seed the 10,000-post fixture (about 27 records/s).

`seed_ruxbase.py` stays unchanged: it is part of the research path's contract.

## Frozen interfaces

### `singlehost/seeding.py`

```python
MODES = ("native", "fast")

@dataclass(frozen=True)
class SeedConfig:
    mode: str = "fast"
    workers: int = 4        # 1, 2, 4 or 8
    batch_size: int = 100   # 25..500, within the engine's batch settings

Progress = Callable[[str, int, int], None]   # stage, records done, records total

def provision(stack, manifest: dict, work: Path, config: SeedConfig,
              progress: Progress = no_progress) -> dict:
    """Same precondition and credentials result as fixtures.provision: a fresh running
    application on an empty database. Returns {"users", "superuser", "stats"}."""
```

`stats`: `{"mode", "workers", "batch_size", "records", "records_per_second", "timings": {stage_seconds}}`.
On return the engine settings equal `fixtures.BATCH_SETTINGS`, as after `fixtures.provision`.
`fast` uses the API for collections, tenants, users and categories, and `COPY ... FROM STDIN`
for posts and comments.

### `singlehost/cache.py`

```python
def list_entries(home: Path) -> list[dict]     # key, dataset, revision, mode, scenarios,
                                               # size_bytes, created_unix, status: ok|corrupt|incomplete
def inspect(home: Path, dataset: int) -> list[dict]      # entries of that size, with manifest bindings
def verify(home: Path, dataset: int | None = None) -> list[dict]   # {key, ok, problem}
def prune(home: Path, dry_run: bool = True) -> list[dict]   # only incomplete or corrupt entries
def require_disk(home: Path, posts: int) -> None            # raise before an unaffordable seed
```

Cache root: `$RUXBENCH_HOME`, else `~/.cache/ruxbench`. Entries stay in `snapshots/<key>/`.
Normal cleanup never deletes them.

### Compatibility (integration)

A snapshot is keyed by what decides its content: fixture, seeding mode, PostgreSQL, scenarios and
the engine's **contract fingerprint**. The fingerprint is taken from a fresh install on which the
benchmark collections and one record of each were created through the API: database schema, applied
migrations and the rows of every table (settings included, request log excluded), with ids, tokens,
hashes and timestamps reduced to their shape. It also covers the PostgreSQL image and the seeding
code. The revision is provenance. A different fingerprint means a new seed.

Only the base data is shared between revisions. Snapshots with scenarios prepared stay with the
revision that prepared them, because the probe does not cover what preparation stores.

Its limit: a difference that only shows on other records or later requests is not observed, such as
a write path that treats some values differently, or a migration that only rewrites rows a fresh
install does not have.

Snapshots made before this change are kept and listed, but not reused.

## Behaviour worth knowing

- Users are inserted in batches of 10 whatever `--batch-size` says: the engine hashes passwords one
  after another inside each batch transaction.
- A lost reply is resolved by reading which ids exist: all present is done, none means resend
  (3 attempts), partial stops the seed.
- After seeding, every dataset field of every row is checked in the database. Through the API only
  totals and first and last pages are checked.
- `fast` is used, cached or not, only while the fingerprint is listed in `fast_seed_contracts`. The
  fingerprint changes with the PostgreSQL image, the seeding code and anything the probe's records
  leave behind, such as a new per-record hook; each new one needs the equivalence test.
- `fast` also refuses a posts or comments table with a column it does not fill.
- `auto` never starts a native seed above 25,000 posts or a fast one above 100,000.
- **Fixed:** creating the disposable superuser failed intermittently because about one generated
  password in 64 starts with `-`, which the engine's command line read as a flag. All retries reused
  the same password. Reproduced on a real engine (`unknown shorthand flag`), fixed by passing `--`
  before the positional arguments; the retry loop is gone. A failure's output is kept privately in
  `$RUXBENCH_HOME/stacks/upsert-failures.log`.
- Scenario snapshots are still full dumps, not overlays on the base one.
- Invalidation: `cache invalidate` discards an entry with its base and every entry prepared from
  that base; raising `compat.CONTRACT_VERSION` invalidates all.
- The disk check covers the cache and, where it is a local path, Docker's data directory.

## Equivalence

Proven at 10,000 posts, and only at that size, for revisions 45184bc3 and d3698dee with
`tests/test_sh_seeding_equivalence.py` against the research seeder; the reports are in
`docs/single-host/equivalence/`. Dataset tables are identical in every column. Differences are
random ids, tokens, password hashes and timestamps of the same shape, which native seeding shows
too, and the engine's HTTP request log, which has fewer rows because fewer requests are made.

The same application checks (`tests/seeding_semantics.py`) run on the research-seeded, native and
fast databases and must give equal answers, each also checked against the fixture definition:
filtering (range, relation, text), sorting (two orders and a second page), token refresh, mixed
reads and writes, and realtime delivery to two tenants, each receiving its own events and none of
the other's. With strict row-level security the same checks run again, the policies must be applied,
and PostgreSQL itself must show no post to the engine's API role without an identity, a role that
also holds no insert, update or delete privilege on the table. These checks do not prove which role the engine uses for a given
request.

Realtime for a tenant user needs an active membership in the engine's tenant registry, which the
benchmark fixtures do not create; without it the engine refuses the subscription on every seeding
path. The test adds two memberships to its disposable database.

## Measurements

arm64 Mac, Docker, `dev` profile (app and PostgreSQL 1.5 vCPU). **Not VPS results** and not
comparable with them. `seeding.provision` only, unless stated. These are earlier runs than the
equivalence reports, whose timings differ (on a busier machine: native 51 s, fast about 24 s).

| 10,000 posts (20,700 records) | Seconds |
|---|---|
| Research seeder | 31–74 |
| Native, 4 workers, batch 100 | 19–36 |
| Fast, 4 workers, batch 100 | 15, of which 13 hash 200 passwords and under 1 is COPY |

| Whole `ruxbench seed`, wall seconds (one run each) | Cold | Cached |
|---|---|---|
| 10,000 posts | 35 | 8 |
| 100,000 posts | 38 | 10 |

The cold runs include the image build from a warm Docker cache, service start and snapshot.

## VPS validation of fast seeding (2026-12-23)

Harness 1129a54, engine 45184bc3, 8 vCPU / 24 GB VPS, empty dataset cache at the start, one run of
each step unless stated, 1,561 of 1,800 authorised seconds used. Cold seeding used the provisioning
limits (app 3 vCPU / 4 GiB, PostgreSQL 4 / 10 GiB) and no swap was used. The measured runs started
from cached data and ran at the run limits; raising, restoring and then measuring within one run was
not exercised.

| Seconds | Whole command | Data only | Target | Met |
|---|---|---|---|---|
| Cold, 10,000 posts | 134.8 | 42.8 (seed and preparation) | 30 | no |
| Cached, 10,000 posts | 29.0, then 48.7 | 19.6 (second run) | 5 | no |
| Cold, 100,000 posts | 250.3 | 100.0 (seed and preparation) | 300 | yes |
| Cached, 100,000 posts | 59.5, then 43.3 | 19.0 (second run) | 30 | data only |

- Cold "data only" leaves out snapshot creation, restore and template copy.
- "Data only" for a cached run is `provision_seconds`: restore with verification, about 14 s at
  both sizes, plus template copy. The rest of the command is image build (8-14 s), service start
  and cleanup. Restore cost did not grow with the dataset, so it is mostly fixed overhead; its
  parts were not measured.
- Records per second: 20,700 records in 38.6 s of seeding (about 540/s); 200,700 in at most 100 s (at
  least 2,000/s). `COPY` itself wrote posts at about 20,900/s and comments at about 6,700/s at 100,000.
- The research seeder took 750 s for 10,000 posts on the same host and engine revision, at the
  smaller run limits (one observation; another run that day logged 416 s of seeding). The native mode was not run on this host.
- Why the 10,000 cold run misses its target is only partly attributed: hashing 200 passwords took
  about 11 s and `COPY` about 1 s. A later `seed` overwrites the earlier run's `.timing.json` for
  the same dataset, so the cold runs' phase timings were lost.
- Cache: 6 hits in 8 lookups, 367 s of seeding and preparation avoided; five datasets, 28 MB on
  disk. `cache verify` passed the four that existed when it ran; the fifth, created afterwards,
  passed the restore digest checks of the scenario run (10,000 posts: 1.4 MB; 100,000: 11.8 MB). They were left on the host.
- Quick with cached data: COMPLETE and verified, 12 valid trials, 337 s for the whole command.
- Eleven scenarios on fast data: every correctness check passed, 10 trials valid. `realtime` is
  INVALID: all 660 expected deliveries arrived, none missing or duplicated, but 34 publications
  were dropped because the writers were busy, so the planned load was not offered; p99 delivery
  latency was 2.1 s.
- Standard was not run.

## Checklist

- [x] Concurrent native seeding with connection reuse, reconciliation and progress
- [x] COPY fast path
- [x] Native/fast equivalence proven on a real engine at 10,000 posts, including filter, sort,
      token refresh, mixed use, realtime and strict row-level security
- [x] Persistent cache: list, inspect, verify, prune, invalidate, disk check, legacy reuse
- [x] Contract fingerprint and cross-revision reuse
- [x] `seed --mode auto|native|fast|cached`, automatic selection, `cache` commands, JSON output
- [x] Provisioning resource profile, restored before measurement (raising exercised on Linux; restore-then-measure in one run not)
- [x] Reset reads database state in one session, same checks (on Linux: 83 s over 11 trials, 69 s over 12)
- [x] Timings, cache hit rate, time saved and documentation
- [x] Intermittent superuser failure: cause found and fixed
- [x] Regression, Go race and independent audit (APPROVE at f875b9e); CI status is on the pull request
- [x] Live validation of fast seeding and the cache on the VPS (results above)
- [ ] Time targets: 10,000 cold and cached, and the whole-command 100,000 cached, are missed
- [ ] Native/fast comparison on the VPS, Standard, and reuse across engine revisions: not run

## Cache hit rate and time saved

Each dataset records the seconds it took to seed and, for prepared data, to prepare. A later hit
reports those seconds as avoided (restoring is paid either way and is not counted). `.timing.json`
and the run manifest carry `seeding_cache`; `ruxbench cache stats` gives the totals for a cache
directory. A dataset made before costs were recorded counts as a hit of unknown cost.
