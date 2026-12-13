\set post_index random(0, :tenant_posts - 1)
SELECT id,tenant_id,author_id,category_id,title,body,n,published
FROM bench_reference_posts
WHERE id = 'p' || lpad(to_hex(CAST(:tenant AS bigint) + 100 * CAST(:post_index AS bigint)),14,'0')
  AND tenant_id = 't' || lpad(to_hex(CAST(:tenant AS bigint)),14,'0');
