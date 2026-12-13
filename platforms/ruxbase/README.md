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

Stop with `docker compose --env-file .env -f compose.json down` in the unique project directory; do not delete volumes automatically. Seeding, ordinary-user credentials, verified access policies, readiness probe and resource runtime checks are pending. Never use production or a shared Docker host.
