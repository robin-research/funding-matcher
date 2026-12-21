-- Event-driven change-triage (see docs/change-triage-agent.md).
--
-- The freshness worker flags programs obsolete 24/7; instead of draining that queue only via the
-- manual data:change-triage CI job, the worker ENQUEUES a triage event per program as it goes (or
-- stays) obsolete, and a resident outbox-triage worker judges it. Enqueue is coarse ("obsolete");
-- the worker skips precisely via triage_sig when a program's diff hasn't changed since last judged
-- (a cheap no-op, no LLM). Enqueue is EXPLICIT from the worker (not a DB trigger) — the condition is
-- program-level and already computed in Python.

create extension if not exists pgcrypto;

create table if not exists public.program_triage_outbox (
  id uuid primary key default extensions.gen_random_uuid(),
  aggregate_id uuid not null,                 -- the funding_programs.id to triage
  event_type text not null default 'obsolete',
  payload jsonb,
  attempts int not null default 0,
  error text,
  created_at timestamptz not null default now(),
  claimed_at timestamptz,
  processed_at timestamptz
);

create index if not exists program_triage_outbox_created_at_idx
  on public.program_triage_outbox (created_at);

create index if not exists program_triage_outbox_unprocessed_idx
  on public.program_triage_outbox (processed_at)
  where processed_at is null;

-- At most ONE pending event per program (dedup): a still-obsolete program is enqueued every sweep,
-- but there is never more than one outstanding event for it. Race-safe via ON CONFLICT.
create unique index if not exists program_triage_outbox_one_pending_idx
  on public.program_triage_outbox (aggregate_id)
  where processed_at is null;

-- Enqueue iff there is no pending event for the program (fire-and-forget from the freshness worker).
create or replace function public.enqueue_program_triage(p_program_id uuid)
returns void
language sql
security definer
set search_path = ''
as $$
  insert into public.program_triage_outbox (aggregate_id)
  values (p_program_id)
  on conflict (aggregate_id) where (processed_at is null) do nothing;
$$;

comment on function public.enqueue_program_triage(uuid)
  is 'Enqueue a change-triage event for a program (no-op if one is already pending).';

-- Claim a batch (skip-locked; reclaim stale; give up after p_max_attempts). Same shape as the
-- other outbox claim RPCs.
create or replace function public.claim_program_triage_outbox(
  p_limit integer default 20,
  p_max_attempts integer default 5,
  p_stale_seconds integer default 900
)
returns setof public.program_triage_outbox
language plpgsql
security definer
set search_path = ''
as $$
declare
  r public.program_triage_outbox%rowtype;
begin
  for r in
    select * from public.program_triage_outbox
     where processed_at is null
       and (claimed_at is null or claimed_at < (now() - make_interval(secs => p_stale_seconds)))
       and attempts < p_max_attempts
     order by created_at
     limit p_limit
     for update skip locked
  loop
    update public.program_triage_outbox
       set claimed_at = now(), attempts = attempts + 1
     where id = r.id;
    return next r;
  end loop;
  return;
end;
$$;

comment on function public.claim_program_triage_outbox(integer, integer, integer)
  is 'Claims a batch of change-triage outbox events.';
