-- Freshness detection v2 (see docs/freshness-detection.md): history-based.
-- Replaces the per-source baseline (program_source_checks) with a program-level
-- permanent anchor + a bounded rolling log, so a pure classify() over (anchor, log)
-- distinguishes a real, persisted change from day-to-day page noise.

-- 1) Program-level freshness state on funding_programs.
alter table public.funding_programs
  -- The combined content signature as of the last curation (scrape/promote/edit).
  -- Permanent: never pruned, reset only on re-curation.
  add column if not exists content_anchor text,
  add column if not exists content_anchor_at timestamptz,
  -- Rolling log of recent per-sweep signatures: [{"at": iso, "sig": "<hex>|UNREACHABLE|UNVERIFIABLE"}, ...]
  add column if not exists content_history jsonb not null default '[]'::jsonb;

-- source_check_status is a free-text column (no check constraint); it now also takes
-- the value 'unstable' in addition to 'changed' / 'unreachable' / 'unverifiable'.

-- 2) Drop the v1 per-source baseline table — v2 keeps state program-level.
drop table if exists public.program_source_checks;
