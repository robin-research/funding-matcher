-- Admin-panel support: a curator-visible "modified" timestamp on live programs,
-- and a per-job scraping budget tier.
--
-- 1) funding_programs.updated_at — reflects a CURATOR edit (admin panel / promote-
--    update). It is deliberately NOT bumped by the post-insert enrichment workers
--    (codegen / tagging / vectorstore), so a freshly seeded or promoted program
--    keeps updated_at == created_at until a human actually edits it. That lets the
--    UI show "Geändert" only when the row was genuinely changed.
alter table public.funding_programs
  add column if not exists updated_at timestamptz;

-- Backfill existing rows to created_at so none read as "just modified".
update public.funding_programs set updated_at = created_at where updated_at is null;

alter table public.funding_programs alter column updated_at set default now();
alter table public.funding_programs alter column updated_at set not null;

-- 2) scrape_jobs.tier — the budget tier the curator picked for a job. Drives the
--    scraper's credit budget + reasoning model (see src/assistants/scraper).
--    'standard' matches the previous fixed behaviour, so existing rows are unchanged.
alter table public.scrape_jobs
  add column if not exists tier text not null default 'standard'
    check (tier in ('sparsam', 'standard', 'gruendlich'));
