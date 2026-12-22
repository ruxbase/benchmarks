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

## Checklist

- [ ] Concurrent native seeding with connection reuse, reconciliation and progress
- [ ] COPY fast path
- [ ] Native/fast equivalence proven on a real engine at bounded scale
- [ ] Persistent cache: list, inspect, verify, prune, disk check, legacy reuse
- [ ] Contract fingerprint and cross-revision reuse
- [ ] `seed --mode auto|native|fast|cached`, automatic selection, `cache` commands, JSON output
- [ ] Provisioning resource profile, restored and verified before measurement
- [ ] Reset overhead reduced with the same verification
- [ ] Timings and documentation
- [ ] Regression, Go race, CI, independent audit
- [ ] Live validation on the VPS (needs remaining budget)
