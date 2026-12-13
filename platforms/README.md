# Platform deployment adapters (partial)

A Ruxbase diagnostic Compose generator and generic static inventory are implemented. Offline competitor fixture exports are now implemented for [Supabase](supabase/FIXTURE.md), [Appwrite](appwrite/FIXTURE.md) and [TrailBase](trailbase/FIXTURE.md). Live setup, auth and ranked seeding remain pending.

Each adapter must pin upstream source/image digests, provision a disposable official deployment, seed equivalent synthetic records, expose ordinary-user credentials via environment variables, emit equivalent API requests and validate persistence/denied access, and capture resources of the entire stack. Ruxbase, Supabase Self-Hosted, Appwrite Self-Hosted, TrailBase are ranked; PostgreSQL is an independent reference. Do not compare SQL directly to REST or substitute a hosted platform.

## Source pins

See [sources.lock.json](../configs/sources.lock.json) for proposed exact source revisions verified from official repositories. Supabase uses the self-hosted tag, not developer-update tags. Ruxbase is an exact development main snapshot; it is not a certified release. Image digests and effective Compose topology are deliberately unresolved until each adapter is implemented. `python3 sources.py list` prints the lock and `python3 sources.py verify --platform ruxbase --checkout /path/to/checkout` checks exact local commit/tree and clean status without changing it. This does not verify images or runtime. Do not run a ranked benchmark until those pins and disposable deployment checks pass.

## Deployment inventory

- [Ruxbase diagnostic deployment](ruxbase/README.md)
- [Supabase Self-Hosted](supabase/README.md)
- [Appwrite Self-Hosted](appwrite/README.md)
- [TrailBase](trailbase/README.md)
- [PostgreSQL reference](postgresql/README.md)

For a locally rendered Compose JSON, store it in a private temporary directory (it can contain secrets), then run `python3 deployment.py inventory --compose-json /path/to/private-config.json --cpu-budget 5 --memory-budget 6g`. It checks declared limits, digest syntax, service isolation-sensitive settings and aggregate budgets, and reports only sanitized metadata. A static PASS is never runtime verification. A diagnostic configuration with local build or unresolved image digest will intentionally return REVIEW_REQUIRED. Do not disable official required services to pass the check.
