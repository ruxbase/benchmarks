# Live Supabase core diagnostic

The workflow uses official pinned self-hosted v0.8.6 Compose source, with its db/auth/rest/realtime services and database initialization files. It generates disposable secrets with the pinned upstream script, resolves Compose privately, selects those four services and binds direct APIs to loopback. It uses the native Auth admin endpoint solely to provision 200 synthetic accounts, then runs ordinary password logins, complete canonical fixture readback, RLS-positive and denied reads, ordered queries, owner update and restoration. No service-role key is used for ordinary data probes. No credentials or raw service logs are published. A new ephemeral GitHub runner and disposable project are mandatory; this is not a general production deployment script.

The ten-minute CI ceiling includes downloading and preparing images. No timed benchmark runs are performed. Direct PostgREST/Auth bypass the official gateway and other services, so this is not a full self-hosted topology or ranked resource comparison. Image IDs are observed, not pre-pinned registry digests. Full storage, gateway, runtime digest admission and equivalent competitive loads remain pending. Official source tags/configuration must be verified before a ranked campaign.

References: https://supabase.com/docs/guides/self-hosting/docker and https://supabase.com/docs/guides/database/postgres/row-level-security.

## Realtime diagnostic candidate

Uses official supabase/realtime:v2.177.1 from pinned Compose, only loopback port 18401, the self-host tenant host realtime-dev.localhost (fresh hosted runner alias), publication of bench_posts only. No grants or RLS changes. Node built-in WebSocket protocol v1 waits for join reply and Postgres subscription status; three ordinary users and an anonymous observer subscribe without tenant filters. Four owner PATCH operations with exact readback must produce six matching subscriber-event pairs, no anonymous/foreign/duplicate/missing events; restore two posts and independently verify all 1,100 canonical rows. Direct APIs, no gateway or full topology admission, no performance ranking. No dependencies installed for WebSocket; runtime version recorded. Live CI pending.

References: https://supabase.com/docs/guides/realtime/protocol and https://supabase.com/docs/guides/realtime/postgres-changes; pinned realtime v2.177.1 user_socket.ex, realtime_channel.ex, database.ex, priv/repo/seeds.exs.
