# Raw PostgreSQL reference (unranked)

The point-read reference bypasses the HTTP, authentication, policy and serialization layers. It is **not equivalent to BaaS operations**, and must never be included in their rankings. The fixture contains only canonical posts; it does not replicate the full application database.

On an exclusive disposable PostgreSQL 18 instance, generate a verified small dataset and create a new SQL export:

```sh
python3 dataset.py generate --profile small --seed 42 --out datasets/generated
python3 reference.py export --dataset datasets/generated --out /private/reference.sql --confirm-disposable
# Configure the disposable database via standard PG* environment variables; never production.
psql -X -v ON_ERROR_STOP=1 -f /private/reference.sql
psql -X -q -v ON_ERROR_STOP=1 -f platforms/postgresql/verify.sql > /private/reference.csv
python3 reference.py verify-csv --dataset datasets/generated --csv /private/reference.csv
pgbench -n -M prepared -c 4 -j 2 -T 10 -R 100 -D tenant=0 -D tenant_posts=100 -f platforms/postgresql/point-read.sql
```

tenant_posts is the canonical post count divided by 100. The script uses random reads within one tenant; it is a diagnostic independent reference, not a matched round-robin HTTP result. Record PostgreSQL and pgbench versions, effective settings, topology and resource limits separately. CI runs a real PG18 service and verifies every persisted post field, then runs a 10-second pgbench diagnostic. CI values are not competitive scores.
