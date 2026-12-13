# Appwrite read-only fixture export

Use the pinned self-hosted 2.8.0 deployment, a disposable project, database ID bench, five bench-prefixed tables, row security enabled and **no table-wide permissions**. Create the 200 ordinary users with the official administrative API or console, then record their actual distinct account IDs in a private JSON mapping from canonical logical user IDs to Appwrite user IDs.

Run `python3 competitor_fixtures.py --platform appwrite --dataset datasets/generated --auth-map /private/map.json --out /private/appwrite-export --confirm-disposable`.

The exporter emits one JSONL file per table containing individual Create Row REST request bodies (rowId, data, permissions), plus a table contract. Use the official TablesDB endpoint POST /v1/tablesdb/bench/tables/bench_TABLE/rows only in the disposable stack, with a scoped administrative setup key. The API key must never be used for timed requests. The two users in each tenant have row-specific read permission; user profiles are self-only. No ordinary write permission is granted. Logical references are strings, not implemented native relationship columns; relation benchmarks are not equivalent and remain pending. Schema sizing, column/index readiness, real account mapping, API import, full persisted-value verification and actual ACL tests are pending. Do not publish private export files.

Reference: https://appwrite.io/docs/advanced/security/permissions and https://appwrite.io/docs/references/cloud/server-rest/tablesDB (REST shape reference; use the pinned self-hosted stack, never cloud).
