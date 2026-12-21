-- Funding-program ingestion: the scraper front-end for funding_programs.
--
-- Pipeline:
--   scrape_jobs (manual enqueue of URL-sets)
--     -> scraper worker runs the LangGraph agent
--     -> scraped_programs (staging; nothing downstream fires)
--     -> curator approves + sets promotion_target (null=new | existing id=update)
--     -> promote: insert/update funding_programs -> existing outbox triggers re-enrich.
--
-- Identity is a DELIBERATE curator decision at promotion (promotion_target), NOT an
-- automatic key — so this migration adds no unique constraint for that purpose.

create extension if not exists pgcrypto;

-- 1) Provenance columns on funding_programs ---------------------------------
-- The scraped markdown body lands in the existing `description` column; these
-- carry the rest of the structured record. They are NOT referenced by any
-- existing trigger/outbox payload, so enrichment behaviour is unchanged.
alter table public.funding_programs
  add column if not exists group_id text,
  add column if not exists language text,
  add column if not exists source_meta jsonb;

-- 2) scrape_jobs: the input queue (you enqueue URL-sets) ---------------------
create table if not exists public.scrape_jobs (
  id uuid primary key default extensions.gen_random_uuid(),
  provided_urls jsonb not null,           -- [{role, url}, ...] seeds for one program
  dataset text not null default 'default',
  status text not null default 'queued'
    check (status in ('queued','claimed','done','error')),
  requested_by text,
  result_count int,                        -- staging rows produced (set on success)
  attempts int not null default 0,
  error text,
  created_at timestamptz not null default now(),
  claimed_at timestamptz,
  processed_at timestamptz
);

create index if not exists scrape_jobs_created_at_idx
  on public.scrape_jobs (created_at);

create index if not exists scrape_jobs_unprocessed_idx
  on public.scrape_jobs (processed_at)
  where processed_at is null;

-- Claim a batch atomically (mirrors claim_program_tagging_outbox). Defaults are
-- small: the ScrapeGraph rate limit makes scraping low-concurrency, and a job can
-- take minutes, so the stale window is generous.
create or replace function public.claim_scrape_jobs(
  p_limit integer default 2,
  p_max_attempts integer default 5,
  p_stale_seconds integer default 1800
)
returns setof public.scrape_jobs
language plpgsql
security definer
set search_path = ''
as $$
declare
  r public.scrape_jobs%rowtype;
begin
  for r in
    select * from public.scrape_jobs
     where processed_at is null
       and (claimed_at is null or claimed_at < (now() - make_interval(secs => p_stale_seconds)))
       and attempts < p_max_attempts
     order by created_at
     limit p_limit
     for update skip locked
  loop
    update public.scrape_jobs
       set claimed_at = now(), attempts = attempts + 1, status = 'claimed'
     where id = r.id;
    return next r;
  end loop;
  return;
end;
$$;

comment on function public.claim_scrape_jobs(integer, integer, integer)
  is 'Claims a batch of scrape jobs for the funding-program scraper worker.';

-- 3) scraped_programs: staging (worker writes here; curator approves) --------
-- One scrape_job can produce several rows (a source page that splits, §5).
-- No trigger here on purpose: nothing is embedded/tagged until promotion.
create table if not exists public.scraped_programs (
  id uuid primary key default extensions.gen_random_uuid(),
  job_id uuid references public.scrape_jobs(id) on delete set null,
  -- core program fields (mirror funding_programs; description = markdown body)
  name text not null,
  organization text not null,
  url text not null,                       -- canonical_url (canonical_urls[0])
  description text,
  language text,
  group_id text,
  dataset text not null default 'default',
  -- provenance / QA — provided_urls, canonical_urls, sources, pdf_followed,
  -- split_uncertain, notes (everything that maps to funding_programs.source_meta)
  source_meta jsonb,
  scrape_status text,                      -- the program's own ok|partial|gave-up:*
  confidence text,
  -- review workflow
  review_status text not null default 'pending'
    check (review_status in ('pending','approved','rejected')),
  promotion_target uuid,                   -- null = create new; else funding_programs.id to update
  promoted_program_id uuid,                -- the resulting funding_programs.id (set on promote)
  reviewer text,
  reviewed_at timestamptz,
  promoted_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists scraped_programs_pending_idx
  on public.scraped_programs (created_at)
  where review_status = 'pending';

create index if not exists scraped_programs_job_idx
  on public.scraped_programs (job_id);

create index if not exists scraped_programs_dataset_idx
  on public.scraped_programs (dataset);
