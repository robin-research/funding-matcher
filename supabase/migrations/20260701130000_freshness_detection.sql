-- Freshness / obsolescence detection (see docs/freshness-detection.md).
-- A background worker fingerprints each live program's source URLs and flags the
-- program 'obsolete' when a source changed or went away. The flag lives on
-- funding_programs so the admin UI needs no joins; per-source baselines live in
-- program_source_checks (worker-only).

-- 1) Flag + freshness columns on funding_programs.
alter table public.funding_programs
  add column if not exists is_obsolete boolean not null default false,
  add column if not exists source_check_status text,   -- 'changed' | 'unreachable'
  add column if not exists source_changed_at timestamptz,
  add column if not exists source_checked_at timestamptz;

-- Filter support for "nur veraltete".
create index if not exists funding_programs_obsolete_idx
  on public.funding_programs (is_obsolete)
  where is_obsolete;

-- Round-robin support: pick the least-recently-checked non-obsolete programs first.
create index if not exists funding_programs_source_checked_idx
  on public.funding_programs (source_checked_at nulls first)
  where is_obsolete = false;

-- 2) Per-source baselines. One row per (program, url). Worker-only.
create table if not exists public.program_source_checks (
  id uuid primary key default extensions.gen_random_uuid(),
  program_id uuid not null references public.funding_programs(id) on delete cascade,
  url text not null,
  source_type text not null default 'html',   -- 'html' | 'pdf'
  method text not null default 'http',         -- 'http' | 'sgai' (sgai reserved for phase 2)
  -- fingerprint: content_hash for html/sgai; etag/last_modified/content_length for pdf
  content_hash text,
  etag text,
  last_modified text,
  content_length bigint,
  status text not null default 'ok'
    check (status in ('ok', 'changed', 'unreachable', 'unverifiable')),
  fail_count int not null default 0,
  last_checked_at timestamptz,
  last_changed_at timestamptz,
  created_at timestamptz not null default now(),
  unique (program_id, url)
);

create index if not exists program_source_checks_program_idx
  on public.program_source_checks (program_id);
