# Ruxbase diagnostic deployment

Source: exact development commit in the [source lock](../../configs/sources.lock.json). The Go Dockerfile and PostgreSQL settings are based on the pinned upstream [Dockerfile](https://github.com/AbdullahZaher/ruxbase/blob/45184bc3ee5eb05ea30e58bac8374c1bd958febf/Dockerfile), [Compose](https://github.com/AbdullahZaher/ruxbase/blob/45184bc3ee5eb05ea30e58bac8374c1bd958febf/docker-compose.yml) and [benchmark Compose](https://github.com/AbdullahZaher/ruxbase/blob/45184bc3ee5eb05ea30e58bac8374c1bd958febf/bench/docker-compose.yml). The PostgreSQL image digest is sourced from the latter, not newly resolved against a registry.

On a dedicated disposable Docker host, using a fresh exact source checkout without ignored files, prepare a new directory outside the source and benchmark repositories:

```sh
python3 deployment.py prepare-ruxbase --checkout /path/to/ruxbase --out /path/to/new-bench-dir --confirm-disposable
cd /path/to/new-bench-dir
docker compose --env-file .env -f compose.json config --quiet
docker compose --env-file .env -f compose.json up --build --wait --wait-timeout 120
docker compose --env-file .env -f compose.json ps
```

The build/pull time is separate from measurement; impose an operator-controlled setup deadline. This command starts a diagnostic stack, not a ranked benchmark. API binds to loopback (18090 by default); database is not published. Project and volumes are uniquely named; credentials are randomly generated in a private file. The DB identity is the legacy owner-capable bootstrap role, **not** the restricted production serving contract. No strict RLS claims. The app image is locally built from the exact checkout and needs independent runtime image/provenance evidence. The receipt does not attest that Docker ran or that the host is isolated.

Stop with `docker compose --env-file .env -f compose.json down` in the unique project directory; do not delete volumes automatically. Diagnostic seeding and ordinary-user probes are implemented below but have not been run against a real stack. Readiness and resource runtime checks remain pending. Never use production or a shared Docker host.

## Diagnostic fixture seeding

After starting the fresh diagnostic stack, initialize a new superuser using the local dashboard. Enable Batch API **only in this disposable stack** (Settings: enabled, maxRequests >= 25, timeout >= 20 seconds); the seeder refuses to change settings. Use a private output directory outside both Git checkouts. Export BENCH_ADMIN_EMAIL and BENCH_ADMIN_PASSWORD securely in the shell, not in command arguments or a tracked file. The seed tool targets only the local Linux Docker socket and the receipt-bound loopback port, verifies the running project/service port mappings, and requires explicit disposable confirmation. It refuses pre-existing bench collections; no deletes or upserts. A partial run is not resumable; use a fresh disposable stack after investigating.

```sh
python3 dataset.py generate --profile small --seed 42 --out datasets/generated
# Setup is not measured; enforce an external wall deadline as well.
timeout 360s python3 seed_ruxbase.py --deployment /path/to/new-bench-dir --dataset datasets/generated --out /path/to/new-private-seed-dir --setup-seconds 300 --confirm-disposable
```

The tool creates five bench-prefixed collections, native relation fields and an auth collection. It submits 25-record create batches and verifies every persisted canonical field and exact count via paginated admin reads. It stores generated ordinary-user passwords only in a 0600 private file. Two users from different tenants then exercise allowed reads, denied reads/updates, unfiltered tenant lists, anonymous denial/empty list, and one allowed persisted title update restored to the original value. The remaining CRUD permissions are intentionally locked; complete CRUD, equivalent competitors and restricted database-role/RLS verification are still pending. This is a diagnostic API-rule probe, not a ranked run. The setup deadline is checked between requests and socket timeouts; the external timeout enforces the wall ceiling. A killed process may leave INCOMPLETE evidence. Do not publish the private directory or credentials.

Source API contracts: [collection model](https://github.com/AbdullahZaher/ruxbase/blob/45184bc3ee5eb05ea30e58bac8374c1bd958febf/core/collection_model.go), [batch API](https://github.com/AbdullahZaher/ruxbase/blob/45184bc3ee5eb05ea30e58bac8374c1bd958febf/apis/batch.go), [batch settings](https://github.com/AbdullahZaher/ruxbase/blob/45184bc3ee5eb05ea30e58bac8374c1bd958febf/core/settings_model.go). Live verification is required before relying on the schema and rule syntax.
