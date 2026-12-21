-- Outbox for the GLiNER-based tagger worker (outbox-tagger).
-- Mirrors the codegen pattern: emit on INSERT and when description changes.
-- Tags are written back into new columns on funding_programs by the worker.

create extension if not exists pgcrypto;

-- 1) New columns on funding_programs to store extraction results
alter table public.funding_programs
  add column if not exists tags jsonb,
  add column if not exists themes text[],
  add column if not exists tags_schema_version text,
  add column if not exists tags_extracted_at timestamptz;

-- GIN index lets `WHERE 'theme_x' = ANY(themes)` use the index for cheap filtering.
create index if not exists funding_programs_themes_gin
  on public.funding_programs using gin (themes);

-- 2) Outbox table for the tagger
create table if not exists public.program_tagging_outbox (
  id uuid primary key default extensions.gen_random_uuid(),
  aggregate_id uuid not null,
  event_type text not null check (event_type in ('insert','update')),
  payload jsonb,
  attempts int not null default 0,
  error text,
  created_at timestamptz not null default now(),
  claimed_at timestamptz,
  processed_at timestamptz
);

create index if not exists program_tagging_outbox_created_at_idx
  on public.program_tagging_outbox (created_at);

create index if not exists program_tagging_outbox_unprocessed_idx
  on public.program_tagging_outbox (processed_at)
  where processed_at is null;

-- 3) Trigger function: emit on INSERT, or on UPDATE only when description changed.
--    Skipping UPDATEs that touch only `code` or `tags` prevents re-tagging loops
--    when the codegen worker or the tagger itself writes back.
create or replace function public.program_tagging_emit_outbox()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  v_event text;
  v_payload jsonb;
  v_id uuid;
begin
  if (tg_op = 'INSERT') then
    v_event := 'insert';
    v_id := NEW.id;
    v_payload := jsonb_build_object(
      'id', NEW.id,
      'name', NEW.name,
      'url', NEW.url,
      'description', NEW.description,
      'dataset', NEW.dataset
    );
  elsif (tg_op = 'UPDATE') then
    if NEW.description is distinct from OLD.description then
      v_event := 'update';
      v_id := NEW.id;
      v_payload := jsonb_build_object(
        'id', NEW.id,
        'name', NEW.name,
        'url', NEW.url,
        'description', NEW.description,
        'dataset', NEW.dataset
      );
    else
      return NEW;
    end if;
  else
    return NEW;
  end if;

  insert into public.program_tagging_outbox(aggregate_id, event_type, payload)
  values (v_id, v_event, v_payload);
  return NEW;
end;
$$;

drop trigger if exists trg_program_tagging_emit_outbox_ins on public.funding_programs;
create trigger trg_program_tagging_emit_outbox_ins
after insert on public.funding_programs
for each row execute function public.program_tagging_emit_outbox();

drop trigger if exists trg_program_tagging_emit_outbox_upd on public.funding_programs;
create trigger trg_program_tagging_emit_outbox_upd
after update on public.funding_programs
for each row execute function public.program_tagging_emit_outbox();

-- 4) RPC to claim a batch atomically (mirrors claim_funding_program_outbox)
create or replace function public.claim_program_tagging_outbox(
  p_limit integer default 10,
  p_max_attempts integer default 10,
  p_stale_seconds integer default 600
)
returns setof public.program_tagging_outbox
language plpgsql
security definer
set search_path = ''
as $$
declare
  r public.program_tagging_outbox%rowtype;
begin
  for r in
    select * from public.program_tagging_outbox
     where processed_at is null
       and (claimed_at is null or claimed_at < (now() - make_interval(secs => p_stale_seconds)))
       and attempts < p_max_attempts
     order by created_at
     limit p_limit
     for update skip locked
  loop
    update public.program_tagging_outbox
       set claimed_at = now(), attempts = attempts + 1
     where id = r.id;
    return next r;
  end loop;
  return;
end;
$$;

comment on function public.claim_program_tagging_outbox(integer, integer, integer)
  is 'Claims a batch of program tagging outbox events for the GLiNER worker.';
