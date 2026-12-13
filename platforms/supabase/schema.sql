-- Disposable benchmark database only. Run inside the generated transaction.
CREATE TABLE public.bench_tenants (
 id text PRIMARY KEY, name text NOT NULL
);
CREATE TABLE public.bench_users (
 id text PRIMARY KEY, tenant_id text NOT NULL REFERENCES public.bench_tenants(id),
 username text NOT NULL UNIQUE, email text NOT NULL UNIQUE,
 auth_id uuid NOT NULL UNIQUE REFERENCES auth.users(id),
 UNIQUE (tenant_id, id)
);
CREATE TABLE public.bench_categories (
 id text PRIMARY KEY, tenant_id text NOT NULL REFERENCES public.bench_tenants(id),
 name text NOT NULL, UNIQUE (tenant_id, id)
);
CREATE TABLE public.bench_posts (
 id text PRIMARY KEY, tenant_id text NOT NULL REFERENCES public.bench_tenants(id),
 author_id text NOT NULL, category_id text NOT NULL,
 title text NOT NULL, body text NOT NULL, n integer NOT NULL, published boolean NOT NULL,
 UNIQUE (tenant_id, id),
 FOREIGN KEY (tenant_id, author_id) REFERENCES public.bench_users(tenant_id, id),
 FOREIGN KEY (tenant_id, category_id) REFERENCES public.bench_categories(tenant_id, id)
);
CREATE TABLE public.bench_comments (
 id text PRIMARY KEY, tenant_id text NOT NULL REFERENCES public.bench_tenants(id),
 post_id text NOT NULL, author_id text NOT NULL, body text NOT NULL,
 FOREIGN KEY (tenant_id, post_id) REFERENCES public.bench_posts(tenant_id, id),
 FOREIGN KEY (tenant_id, author_id) REFERENCES public.bench_users(tenant_id, id)
);
CREATE INDEX idx_bench_posts_tenant_n ON public.bench_posts (tenant_id, n);
ALTER TABLE public.bench_tenants ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bench_tenants FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.bench_tenants TO anon, authenticated;
ALTER TABLE public.bench_users ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bench_users FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.bench_users TO anon, authenticated;
ALTER TABLE public.bench_categories ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bench_categories FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.bench_categories TO anon, authenticated;
ALTER TABLE public.bench_posts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bench_posts FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.bench_posts TO anon, authenticated;
ALTER TABLE public.bench_comments ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bench_comments FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.bench_comments TO anon, authenticated;
CREATE POLICY bench_self ON public.bench_users FOR SELECT TO authenticated
 USING (auth_id = (select auth.uid()));
CREATE POLICY bench_tenant ON public.bench_tenants FOR SELECT TO authenticated
 USING (id = (select tenant_id from public.bench_users where auth_id = (select auth.uid())));
CREATE POLICY bench_tenant ON public.bench_categories FOR SELECT TO authenticated USING (tenant_id = (select tenant_id from public.bench_users where auth_id = (select auth.uid())));
CREATE POLICY bench_tenant ON public.bench_posts FOR SELECT TO authenticated USING (tenant_id = (select tenant_id from public.bench_users where auth_id = (select auth.uid())));
CREATE POLICY bench_tenant ON public.bench_comments FOR SELECT TO authenticated USING (tenant_id = (select tenant_id from public.bench_users where auth_id = (select auth.uid())));
GRANT UPDATE (title, body, n, published) ON public.bench_posts TO authenticated;
CREATE POLICY bench_owner_update ON public.bench_posts FOR UPDATE TO authenticated
 USING (tenant_id = (select tenant_id from public.bench_users where auth_id = (select auth.uid())) AND author_id = (select id from public.bench_users where auth_id = (select auth.uid())))
 WITH CHECK (tenant_id = (select tenant_id from public.bench_users where auth_id = (select auth.uid())) AND author_id = (select id from public.bench_users where auth_id = (select auth.uid())));
-- INSERT/DELETE intentionally unavailable to ordinary roles in this diagnostic profile.
