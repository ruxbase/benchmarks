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

A snapshot is keyed by what decides its content: fixture, seeding contract and mode, PostgreSQL,
scenarios, and the engine's **contract fingerprint** (schema, applied migrations and collection
definitions of a fresh install with the empty benchmark collections). The revision is provenance.
A different fingerprint means a new seed. Snapshots made before this change are reused only for
their exact revision.

## Behaviour worth knowing

- Users are inserted in batches of 10 whatever `--batch-size` says: the engine hashes passwords one
  after another inside each batch transaction.
- A lost reply is resolved by reading which ids exist: all present is done, none means resend
  (3 attempts), partial stops the seed.
- After seeding, every dataset field of every row is checked in the database. Through the API only
  totals and first and last pages are checked.
- `fast` refuses a posts or comments table with a column it does not fill. A new per-record hook
  would not be caught by that, so each contract needs the equivalence test before it is listed in
  `fast_seed_contracts`.
- Creating the disposable superuser failed twice, intermittently, during development; the cause was
  not found. The idempotent command is now tried up to three times and its output kept privately.
- Scenario snapshots are still full dumps, not overlays on the base one.
- Invalidation: `cache invalidate`, or raising `compat.CONTRACT_VERSION` for all entries.

## Equivalence

Proven at 10,000 posts for revisions 45184bc3 and d3698dee (`tests/test_sh_seeding_equivalence.py`
against the research seeder). Dataset tables are identical in every column. Differences are random
ids, tokens, password hashes and timestamps, which native seeding shows too, and the engine's HTTP
request log, which has fewer rows because fewer requests are made.

## Measurements

arm64 Mac, Docker, `dev` profile (app and PostgreSQL 1.5 vCPU). **Not VPS results** and not
comparable with them. `seeding.provision` only, unless stated.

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

## Checklist

- [x] Concurrent native seeding with connection reuse, reconciliation and progress
- [x] COPY fast path
- [x] Native/fast equivalence proven on a real engine at 10,000 posts
- [x] Persistent cache: list, inspect, verify, prune, invalidate, disk check, legacy reuse
- [x] Contract fingerprint and cross-revision reuse
- [x] `seed --mode auto|native|fast|cached`, automatic selection, `cache` commands, JSON output
- [x] Provisioning resource profile, restored before measurement (not yet exercised on Linux)
- [x] Reset reads database state in one session, same checks (not yet measured on Linux)
- [x] Timings and documentation
- [ ] Regression, Go race, CI, independent audit
- [ ] Live validation of the new seeding on the VPS: **NOT_RUN**, the authorised budget was used
      by the earlier Quick run and comparison
