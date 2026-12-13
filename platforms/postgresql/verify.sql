COPY (SELECT id,tenant_id,author_id,category_id,title,body,n,published FROM bench_reference_posts ORDER BY id) TO STDOUT WITH (FORMAT csv);
