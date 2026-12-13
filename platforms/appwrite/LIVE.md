# Appwrite 2.8.0 live diagnostic adapter

Provision an exclusive, fresh disposable Appwrite 2.8.0 instance using the official [self-hosted installation](https://appwrite.io/docs/advanced/self-hosting/installation). Do not use the upstream development .env, weaken abuse controls or omit required services for competitive measurement. Set a unique Compose project starting with rbbench- and bind every Traefik published port to loopback only. Create an empty Appwrite project with a distinct rbbench- ID and a scoped setup API key (health, users, databases, tables, columns, indexes and rows read/write as required). Register localhost as a permitted web platform. The interactive installer/project creation and runtime digest admission are operator prerequisites, not automated by this adapter.

```sh
# Export the disposable setup key privately (never in arguments, logs or Git).
timeout 330s python3 seed_appwrite.py --origin http://127.0.0.1:18080 --compose-project rbbench-local --project rbbench-test --out /private/new-appwrite-diagnostic --confirm-disposable
```

The tool refuses non-local targets, unexpected version/image, non-loopback gateway bindings and nonempty projects. It creates 200 synthetic users and 1,100 canonical rows (200 posts) in five fresh tables, waits for columns/indexes, checks all persisted fields and row ACLs, and uses two ordinary email/password sessions and JWTs (not setup keys) for exact point reads, ordered queries, foreign/anonymous denial and forbidden writes. Sessions are closed in the end. Setup is bounded, no timed load or production use. No deletion or overwrite of existing data. On failure, discard the disposable project; do not retry in-place. No passwords or tokens are emitted.

Logical text references are not native relationships; ordinary writes remain disabled. The additional numeric index and full official topology must be reviewed for matched comparative workloads. This adapter requires a real operator-provisioned stack; CI runs contract unit tests only and does not assert a live Appwrite result. Source evidence: pinned TablesDB/Tables/Create.php, Columns/Varchar/Create.php, Indexes/Create.php, Rows/Create.php and AccountBase.php. Runtime verification remains open.
