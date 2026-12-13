# TrailBase SQLite fixture export

Use the pinned TrailBase v0.37.5 release in a dedicated disposable SQLite-backed deployment. Create the 200 verified non-admin Auth accounts through the official mechanism. Map canonical user IDs to the existing native Auth UUID bytes represented as exactly 32 lowercase hex characters. The pinned source stores auth identities in _user.id BLOB.

Run `python3 competitor_fixtures.py --platform trailbase --dataset datasets/generated --auth-map /private/map.json --out /private/trailbase-export --confirm-disposable`.

The export has an atomic create-only SQL script with STRICT tables, integer native PKs (canonical sequence +1), unique logical IDs and tenant-consistent foreign keys. It checks mapped Auth emails (the pinned U1785764695 migration stores only verified emails in email), non-admin status and counts. Apply only to the initialized disposable main SQLite database while the server is stopped, using sqlite3 -bail, with a wall deadline; rollback/discard the fresh database on failure. Never run against an existing production database. No changes to Auth tables. Merge the generated record_apis entries into the actual fresh configuration (not a complete textproto file). Authenticated tenant reads and an owner-only posts content-update rule are provided; no world access, create/delete, or identity/reference updates. Validate config acceptance and actual API behavior on the pinned binary. SQLite CI tests validate schema and rows, not TrailBase auth or ACL enforcement. The extra native key is recorded as a schema difference.

References: https://trailbase.io/documentation/apis_record/ and pinned crates/core/proto/config.proto and crates/core/migrations/main/U3__user_id.sql.


## Actual release diagnostic

Live TrailBase CI downloads the pinned v0.37.5 official Linux release archive and verifies its SHA-256 against GitHub release asset metadata. A fresh depot is initialized using the native migration CLI; the private user fixture uses the upstream SQL hash_password function and creates only synthetic non-admin accounts. The historical 1,100-row fixture was imported and checked in SQLite before starting the actual loopback server. Two ordinary password logins, point reads, ordered queries and cross-tenant/anonymous denials are exercised using the real HTTP API. This is a bounded five-minute CI diagnostic, not a verified Docker topology, a load benchmark, or production readiness. No private files or credentials are published. Historical live diagnostic 49093637654 passed.

### Record API compatibility correction

The pinned crates/core/src/records/validate.rs rejects excluding a NOT NULL column without a DEFAULT. Keep bench_users (the private auth mapping) entirely off the Record API rather than weaken its constraint or expose auth_id. Four Record APIs remain; only posts may be updated by their owner. The canonical user rows are still verified in SQLite; user-profile API parity is pending. The live diagnostic explicitly checks that the mapping API is unavailable. This is a source-backed correction to the startup schema failure; live verification is required.

## Owner update contract (candidate)

The shared exported and live config uses the native `_ROW_`, `_USER_`, and `_REQ_FIELDS_` expressions from pinned TrailBase record_api.rs and validate.rs. Only posts receive UPDATE, with both tenant and author identity mapped through the private bench_users table. Five identity/reference fields are denied explicitly and a SQLite trigger rejects changes to their stored values. Content updates remain possible. The live test checks a same-tenant nonowner, a different tenant, anonymous users, foreign post, and all five protected fields; verifies stored rows after each denied mutation; checks the actual owner update, peer visibility, and restoration. No create/delete. The owner contract passed run 49113568051 (9 denials, one persisted and restored update), and was merged into PR #16 by the owner. Do not rank these probes. Appwrite remains read-only: the pinned TablesDB Rows/Update.php and Documents/Update.php accept both row data and mutable permissions, so granting ordinary UPDATE without a verified equivalent field/ACL guard is not acceptable. This is a pending parity blocker, not a declaration that Appwrite lacks update support.

## Actual bounded mixed candidate

The live workflow now uses the canonical small profile (10,000 posts / 20,700 total rows), checksum-verified k6 v2.4.0 and the actual pinned TrailBase binary. It runs 10 RPS for 10 seconds, 80/20 read/update, twenty unique owner updates. Native empty HTTP 200 PATCH acknowledgments are provisional; all twenty must be independently read back and restored through the ordinary API. A separate SQLite scan compares every canonical row after the run. Receipt/report identify empty_ack_then_readback rather than full_record; mixed response latency is not directly comparable. CI remains bounded to five minutes including downloads/setup; live validation pending on this candidate.

## Native realtime diagnostic (candidate)

Pinned TrailBase subscribe/handler.rs and event.rs define GET /api/records/v1/bench_posts/subscribe/*, immediate : ping comment, full Update payload and zero-based per-stream seq. Enable subscriptions only for the posts Record API, with existing tenant read and owner update policies unchanged. Actual live CI connects three ordinary users (two in tenant A, one in B), denies anonymous wildcard and foreign record subscription, performs four acknowledged owner updates with readback, expects exactly six subscriber-event pairs, checks sequence continuity, rejects duplicate/foreign/missing/error frames, observes for four seconds, closes streams and restores both posts. The subsequent independent scan verifies all 20,700 canonical rows. No reconnect, replay, saturation or recovery qualification claims. Single diagnostic, not comparative throughput. CI pending.
