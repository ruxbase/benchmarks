-- Fresh local SQLite-backed TrailBase only. No auth system writes.
CREATE TABLE bench_tenants (
 id INTEGER PRIMARY KEY, logical_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL
) STRICT;
CREATE TABLE bench_users (
 id INTEGER PRIMARY KEY, logical_id TEXT NOT NULL UNIQUE, tenant_id TEXT NOT NULL REFERENCES bench_tenants(logical_id),
 username TEXT NOT NULL UNIQUE, email TEXT NOT NULL UNIQUE,
 auth_id BLOB NOT NULL UNIQUE REFERENCES _user(id), UNIQUE(tenant_id, logical_id)
) STRICT;
CREATE TABLE bench_categories (
 id INTEGER PRIMARY KEY, logical_id TEXT NOT NULL UNIQUE, tenant_id TEXT NOT NULL REFERENCES bench_tenants(logical_id),
 name TEXT NOT NULL, UNIQUE(tenant_id, logical_id)
) STRICT;
CREATE TABLE bench_posts (
 id INTEGER PRIMARY KEY, logical_id TEXT NOT NULL UNIQUE, tenant_id TEXT NOT NULL REFERENCES bench_tenants(logical_id),
 author_id TEXT NOT NULL, category_id TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 n INTEGER NOT NULL, published INTEGER NOT NULL CHECK(published IN (0,1)),
 UNIQUE(tenant_id, logical_id),
 FOREIGN KEY(tenant_id,author_id) REFERENCES bench_users(tenant_id,logical_id),
 FOREIGN KEY(tenant_id,category_id) REFERENCES bench_categories(tenant_id,logical_id)
) STRICT;
CREATE TABLE bench_comments (
 id INTEGER PRIMARY KEY, logical_id TEXT NOT NULL UNIQUE, tenant_id TEXT NOT NULL REFERENCES bench_tenants(logical_id),
 post_id TEXT NOT NULL, author_id TEXT NOT NULL, body TEXT NOT NULL,
 FOREIGN KEY(tenant_id,post_id) REFERENCES bench_posts(tenant_id,logical_id),
 FOREIGN KEY(tenant_id,author_id) REFERENCES bench_users(tenant_id,logical_id)
) STRICT;
CREATE INDEX idx_bench_posts_tenant_n ON bench_posts(tenant_id,n);

-- Defense in depth: immutable post identity/ownership/category after creation.
-- This is a fixture invariant, not an engine change. No privileged bypass.
CREATE TRIGGER bench_posts_immutable_identity BEFORE UPDATE ON bench_posts
WHEN NEW.id IS NOT OLD.id OR NEW.logical_id IS NOT OLD.logical_id
 OR NEW.tenant_id IS NOT OLD.tenant_id OR NEW.author_id IS NOT OLD.author_id
 OR NEW.category_id IS NOT OLD.category_id
BEGIN
 SELECT RAISE(ABORT,'benchmark post identity immutable');
END;
