# Supabase diagnostic fixture adapter

This independently mergeable slice implements the SQL schema, relation constraints, RLS policy, and deterministic fixture export for the already pinned self-hosted v0.8.6 source. It does not connect to any Supabase Cloud project or start a stack.

1. Provision a fresh, isolated official self-hosted stack, with the exact source/image lock, fresh secrets and local access. Runtime digest and topology admission is still pending.
2. Create the 200 canonical synthetic accounts with the official Auth admin interface, confirmed emails and fresh random passwords. Keep all passwords outside Git. The admin interface and login automation are **not implemented** in this slice.
3. Build a private JSON object mapping each canonical user ID to the corresponding real Auth UUID (exactly 200 distinct canonical UUIDs). The script checks the complete map; SQL verifies the existing Auth email matches each canonical record.
4. Generate the verified fixture and export the local-only SQL:

```sh
python3 dataset.py generate --profile small --seed 42 --out datasets/generated
python3 seed_supabase.py --dataset datasets/generated --auth-map /private/auth-map.json --out /private/seed.sql --confirm-disposable
```

5. On the dedicated disposable stack only, run the SQL using its administrative psql connection with ON_ERROR_STOP and a setup wall deadline. Do not run it in production. The script creates fresh bench-prefixed tables in a single transaction and aborts on existing tables, invalid constraints, mismatched counts or Auth emails; no drops/upserts. It grants ordinary roles SELECT, applies RLS via auth.uid() mapped to the canonical tenant/author, and grants UPDATE only for mutable post columns. No ordinary-user INSERT/DELETE. The export is not database execution evidence. PostgREST and real GoTrue login/denial probes and full persisted-value verification remain pending.

CI adds a separate short real-PostgreSQL diagnostic with a synthetic auth.uid() shim, not real Supabase Auth or a full deployment. It uses the existing Ruxbase-source PostgreSQL image digest as a SQL compatibility test, not as a Supabase benchmark image. Do not use the shim on a real stack. The test covers two tenants, anonymous denial, allowed and forbidden update, and immutable ownership. No competitive results.

References: [Supabase RLS](https://supabase.com/docs/guides/database/postgres/row-level-security), [Data API privileges](https://supabase.com/docs/guides/api/securing-your-api), [pinned self-hosted stack](https://github.com/supabase/supabase/tree/d65dacdb74d173f73839c98c09d74ddcc88a6502/docker).
