-- Rescraper agent (see docs/rescraper.md).
--
-- When the freshness worker flags a source obsolete, the change-triage agent judges it; if it keeps
-- a hunk as MEANINGFUL, the rescraper agent is called to update the program's description in place
-- (edit, not re-author). This migration adds:
--   1) funding_program_revisions — append-only description history (revert + audit of every rescrape
--      outcome, including the no-op ones). Rows with a non-null description are revertible versions;
--      rows with a null description are audit entries (no_change_needed / needs_human).
--   2) program_rescrape_outbox + enqueue/claim RPCs — same transactional-outbox shape as
--      program_triage_outbox; enqueued EXPLICITLY by the triage runner when it keeps a hunk.

create extension if not exists pgcrypto;

-- 1) Description revision history -------------------------------------------------------------
create table if not exists public.funding_program_revisions (
  id uuid primary key default extensions.gen_random_uuid(),
  program_id uuid not null references public.funding_programs(id) on delete cascade,
  description text,                    -- the snapshot; NULL for no_change_needed / needs_human audit rows
  origin text not null,               -- 'rescraper' | 'curator' | 'scraper' | 'revert' | 'baseline'
  outcome text,                       -- rescraper rows: 'updated'|'no_change_needed'|'needs_human'; else NULL
  notes text,                         -- curator-facing: what changed & why / why benign / why deferred
  triage_refs jsonb,                  -- {sources:[{url, diff_sig, hunk_keys:[...]}]} that drove this
  reverts_revision_id uuid references public.funding_program_revisions(id) on delete set null,
  created_at timestamptz not null default now(),
  created_by text                     -- 'rescraper' | 'curator' | 'migration' | …
);

create index if not exists funding_program_revisions_program_idx
  on public.funding_program_revisions (program_id, created_at desc);

-- Backfill one baseline version per existing program so a revert always has a floor to return to.
insert into public.funding_program_revisions (program_id, description, origin, notes, created_by)
select id, description, 'baseline', 'Backfill: bestehende Beschreibung als Ausgangsversion.', 'migration'
from public.funding_programs
where not exists (
  select 1 from public.funding_program_revisions r where r.program_id = public.funding_programs.id
);

-- 2) Rescrape outbox --------------------------------------------------------------------------
create table if not exists public.program_rescrape_outbox (
  id uuid primary key default extensions.gen_random_uuid(),
  aggregate_id uuid not null,                 -- the funding_programs.id to rescrape
  event_type text not null default 'triage_keep',
  payload jsonb,
  attempts int not null default 0,
  error text,
  created_at timestamptz not null default now(),
  claimed_at timestamptz,
  processed_at timestamptz
);

create index if not exists program_rescrape_outbox_created_at_idx
  on public.program_rescrape_outbox (created_at);

create index if not exists program_rescrape_outbox_unprocessed_idx
  on public.program_rescrape_outbox (processed_at)
  where processed_at is null;

-- At most ONE pending event per program (dedup): triage may keep on several sweeps, but there is
-- never more than one outstanding rescrape for a program. Race-safe via ON CONFLICT.
create unique index if not exists program_rescrape_outbox_one_pending_idx
  on public.program_rescrape_outbox (aggregate_id)
  where processed_at is null;

-- Enqueue iff no pending event for the program (fire-and-forget from the triage runner).
create or replace function public.enqueue_program_rescrape(p_program_id uuid)
returns void
language sql
security definer
set search_path = ''
as $$
  insert into public.program_rescrape_outbox (aggregate_id)
  values (p_program_id)
  on conflict (aggregate_id) where (processed_at is null) do nothing;
$$;

comment on function public.enqueue_program_rescrape(uuid)
  is 'Enqueue a rescrape event for a program (no-op if one is already pending).';

-- Claim a batch (skip-locked; reclaim stale; give up after p_max_attempts). Same shape as the
-- other outbox claim RPCs.
create or replace function public.claim_program_rescrape_outbox(
  p_limit integer default 10,
  p_max_attempts integer default 5,
  p_stale_seconds integer default 1800
)
returns setof public.program_rescrape_outbox
language plpgsql
security definer
set search_path = ''
as $$
declare
  r public.program_rescrape_outbox%rowtype;
begin
  for r in
    select * from public.program_rescrape_outbox
     where processed_at is null
       and (claimed_at is null or claimed_at < (now() - make_interval(secs => p_stale_seconds)))
       and attempts < p_max_attempts
     order by created_at
     limit p_limit
     for update skip locked
  loop
    update public.program_rescrape_outbox
       set claimed_at = now(), attempts = attempts + 1
     where id = r.id;
    return next r;
  end loop;
  return;
end;
$$;

comment on function public.claim_program_rescrape_outbox(integer, integer, integer)
  is 'Claims a batch of rescrape outbox events.';
