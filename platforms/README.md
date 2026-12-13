# Platform adapters (pending)

Only the generic read probe is implemented. These are the planned adapter contracts, not installed stacks.

Each adapter must pin upstream source/image digests, provision a disposable official deployment, seed equivalent synthetic records, expose ordinary-user credentials via environment variables, emit equivalent API requests and validate persistence/denied access, and capture resources of the entire stack. Ruxbase, Supabase Self-Hosted, Appwrite Self-Hosted, TrailBase are ranked; PostgreSQL is an independent reference. Do not compare SQL directly to REST or substitute a hosted platform.

## Source pins

See [sources.lock.json](../configs/sources.lock.json) for proposed exact source revisions verified from official repositories. Supabase uses the self-hosted tag, not developer-update tags. Ruxbase is an exact development main snapshot; it is not a certified release. Image digests and effective Compose topology are deliberately unresolved until each adapter is implemented. `python3 sources.py list` prints the lock and `python3 sources.py verify --platform ruxbase --checkout /path/to/checkout` checks exact local commit/tree and clean status without changing it. This does not verify images or runtime. Do not run a ranked benchmark until those pins and disposable deployment checks pass.
