-- PostgreSQL diagnostic only. auth.uid() is supplied by the CI shim, not GoTrue.
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claim.sub','00000000-0000-0000-0000-000000000001',true);
DO $$ DECLARE n integer; BEGIN
 SELECT count(*) INTO n FROM public.bench_posts;
 IF n <> 100 THEN RAISE EXCEPTION 'tenant A count %', n; END IF;
 IF EXISTS (SELECT 1 FROM public.bench_posts WHERE tenant_id <> 't00000000000000') THEN RAISE EXCEPTION 'tenant A leak'; END IF;
 IF EXISTS (SELECT 1 FROM public.bench_posts WHERE id='p00000000000001') THEN RAISE EXCEPTION 'cross tenant read'; END IF;
 UPDATE public.bench_posts SET title='diagnostic updated' WHERE id='p00000000000000';
 GET DIAGNOSTICS n = ROW_COUNT;
 IF n <> 1 THEN RAISE EXCEPTION 'own update denied'; END IF;
 UPDATE public.bench_posts SET title='forbidden' WHERE id='p00000000000001';
 GET DIAGNOSTICS n = ROW_COUNT;
 IF n <> 0 THEN RAISE EXCEPTION 'cross tenant update'; END IF;
 BEGIN
  UPDATE public.bench_posts SET tenant_id='t00000000000001' WHERE id='p00000000000000';
  RAISE EXCEPTION 'tenant reassignment allowed';
 EXCEPTION WHEN insufficient_privilege THEN NULL;
 END;
END $$;
SELECT set_config('request.jwt.claim.sub','00000000-0000-0000-0000-000000000003',true);
DO $$ BEGIN
 IF (SELECT count(*) FROM public.bench_posts) <> 100 OR
 EXISTS (SELECT 1 FROM public.bench_posts WHERE tenant_id <> 't00000000000001') THEN
 RAISE EXCEPTION 'tenant B isolation';
 END IF;
END $$;
RESET ROLE;
SET LOCAL ROLE anon;
SELECT set_config('request.jwt.claim.sub','',true);
DO $$ BEGIN
 IF (SELECT count(*) FROM public.bench_posts) <> 0 OR
 (SELECT count(*) FROM public.bench_users) <> 0 THEN RAISE EXCEPTION 'anonymous leak'; END IF;
END $$;
RESET ROLE;
DO $$ BEGIN
 IF (SELECT title FROM public.bench_posts WHERE id='p00000000000000') <> 'diagnostic updated' THEN RAISE EXCEPTION 'update missing'; END IF;
 IF EXISTS (SELECT 1 FROM public.bench_posts WHERE title='forbidden') THEN RAISE EXCEPTION 'forbidden mutation persisted'; END IF;
END $$;
ROLLBACK;
