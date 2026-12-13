# TrailBase read-only SQLite fixture export

Use the pinned TrailBase v0.37.5 release in a dedicated disposable SQLite-backed deployment. Create the 200 verified non-admin Auth accounts through the official mechanism. Map canonical user IDs to the existing native Auth UUID bytes represented as exactly 32 lowercase hex characters. The pinned source stores auth identities in _user.id BLOB.

Run `python3 competitor_fixtures.py --platform trailbase --dataset datasets/generated --auth-map /private/map.json --out /private/trailbase-export --confirm-disposable`.

The export has an atomic create-only SQL script with STRICT tables, integer native PKs (canonical sequence +1), unique logical IDs and tenant-consistent foreign keys. It checks mapped Auth emails (the pinned U1785764695 migration stores only verified emails in email), non-admin status and counts. Apply only to the initialized disposable main SQLite database while the server is stopped, using sqlite3 -bail, with a wall deadline; rollback/discard the fresh database on failure. Never run against an existing production database. No changes to Auth tables. Merge the generated record_apis entries into the actual fresh configuration (not a complete textproto file). Read-only authenticated ACL and tenant predicates are provided; no world access or ordinary mutations. Validate config acceptance and actual API behavior on the pinned binary. SQLite CI tests validate schema and rows, not TrailBase auth or ACL enforcement. The extra native key is recorded as a schema difference.

References: https://trailbase.io/documentation/apis_record/ and pinned crates/core/proto/config.proto and crates/core/migrations/main/U3__user_id.sql.


## Actual release diagnostic

Live TrailBase CI downloads the pinned v0.37.5 official Linux release archive and verifies its SHA-256 against GitHub release asset metadata. A fresh depot is initialized using the native migration CLI; the private user fixture uses the upstream SQL hash_password function and creates only synthetic non-admin accounts. The 1,100-row fixture is imported and checked in SQLite before starting the actual loopback server. Two ordinary password logins, point reads, ordered queries and cross-tenant/anonymous denials are exercised using the real HTTP API. This is a bounded five-minute CI diagnostic, not a verified Docker topology, a load benchmark, or production readiness. No private files or credentials are published. Candidate live results pending.

### Record API compatibility correction

The pinned crates/core/src/records/validate.rs rejects excluding a NOT NULL column without a DEFAULT. Keep bench_users (the private auth mapping) entirely off the Record API rather than weaken its constraint or expose auth_id. Four read-only Record APIs remain. The canonical user rows are still verified in SQLite; user-profile API parity is pending. The live diagnostic explicitly checks that the mapping API is unavailable. This is a source-backed correction to the startup schema failure; live verification is required.
