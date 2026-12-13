# Canonical dataset v1

Use `python3 dataset.py generate --profile small --seed 42 --out datasets/generated` followed by `python3 dataset.py verify --dir datasets/generated`. The output directory must not already exist. Keep generated data out of Git.

The profile row count means **posts**, not the sum of all records. Every fixture includes 100 tenants, 200 ordinary logical users, 400 categories, N posts and N comments. At 100,000 posts, the total is 200,700 records. IDs are deterministic 15-character lowercase alphanumeric logical keys. An adapter must map these to native IDs losslessly and preserve the same fields, ownership, tenant boundaries, relationships, and payload lengths. The 256-byte post body and 128-byte comment body are ASCII. The email domain is reserved for synthetic identities; no passwords or credentials are generated. Each tenant has two users and four categories. The fixture is balanced across tenants; the seed determines content, indexed number and publication state.

The manifest records SHA-256, exact counts, seed and format. Verification streams the expected canonical rows and checks all bytes and hashes. This verifies the input fixture, not successful seeding or database authorization. Platform adapters must verify persisted counts/relationships, ordinary-user read/write and denied cross-tenant access before ranked runs.
