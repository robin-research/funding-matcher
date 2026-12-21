# Supabase

Local Supabase (Postgres) project for ROBIN.

- `config.toml` — local stack configuration (`supabase start`; API on port 54321).
- `migrations/` — the full schema, applied in order: `funding_programs`, the outbox tables and
  triggers that drive the async workers, ingestion staging, freshness tracking, change triage and
  revision history.
- `seed.sql` — loaded by `supabase db reset`; contains the 10 fictional example programs generated from
  `db_seed/example_programs.json` (see [`db_seed/README.md`](../db_seed/README.md)).

```bash
uv run -- supabase start
uv run -- supabase db reset   # wipe, re-apply all migrations, load seed.sql
uv run -- supabase status     # URLs and keys (SUPABASE_SERVICE_ROLE_KEY for .env)
```

Add schema changes as a new migration (`supabase migration new <name>`), and keep each migration
re-runnable. `funding_programs` changes need a matching review of the
`funding_programs_emit_outbox()` trigger and the outbox workers — they include `dataset` in every
INSERT/UPDATE/DELETE payload.
