-- Rescraper reference authority + full revertibility (see docs/rescraper.md).
--
-- Grants the rescraper the ability to add / replace / remove references (with a ≥1-reachable floor
-- and an unreachable-age threshold enforced in code), and makes EVERY program change revertible:
--   1) program_source_freshness.deleted_at — SOFT-delete. An active source is deleted_at IS NULL; a
--      removed one is kept (with its monitoring history) so a revert can reactivate it. The freshness
--      worker and all read paths skip soft-deleted sources.
--   2) funding_program_revisions: sources_snapshot (the full source list AFTER this revision → revert
--      restores it wholesale), source_changes (added/removed/replaced summary for the timeline), and
--      reviewed_at (per-entry „Bestätigen" — the post-hoc curator review, not a gate).
--   3) funding_programs.rescrape_checked_at — cooldown so a settled-unreachable program is retried by
--      the offline-repair trigger at most once per window (not every sweep).

alter table public.program_source_freshness
  add column if not exists deleted_at timestamptz;

create index if not exists program_source_freshness_active_idx
  on public.program_source_freshness (program_id)
  where deleted_at is null;

alter table public.funding_program_revisions
  add column if not exists sources_snapshot jsonb,
  add column if not exists source_changes jsonb,
  add column if not exists reviewed_at timestamptz;

alter table public.funding_programs
  add column if not exists rescrape_checked_at timestamptz;
