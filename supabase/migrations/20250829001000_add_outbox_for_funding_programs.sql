-- Outbox pattern for funding_programs -> Milvus sync

create extension if not exists pgcrypto;

-- 1) Outbox table
create table if not exists public.funding_program_outbox (
  id uuid primary key default extensions.gen_random_uuid(),
  aggregate_type text not null default 'funding_program',
  aggregate_id uuid not null,
  event_type text not null check (event_type in ('insert','update','delete')),
  payload jsonb,
  attempts int not null default 0,
  error text,
  created_at timestamptz not null default now(),
  claimed_at timestamptz,
  processed_at timestamptz
);

create index if not exists funding_program_outbox_created_at_idx
  on public.funding_program_outbox (created_at);

create index if not exists funding_program_outbox_unprocessed_idx
  on public.funding_program_outbox (processed_at)
  where processed_at is null;

-- 2) Trigger function to emit outbox rows
create or replace function public.funding_programs_emit_outbox()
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
      'organization', NEW.organization,
      'url', NEW.url,
      'description', NEW.description,
      'requirements', NEW.requirements,
      'code', NEW.code
    );
  elsif (tg_op = 'UPDATE') then
    v_event := 'update';
    v_id := NEW.id;
    v_payload := jsonb_build_object(
      'id', NEW.id,
      'name', NEW.name,
      'organization', NEW.organization,
      'url', NEW.url,
      'description', NEW.description,
      'requirements', NEW.requirements,
      'code', NEW.code
    );
  elsif (tg_op = 'DELETE') then
    v_event := 'delete';
    v_id := OLD.id;
    v_payload := jsonb_build_object(
      'id', OLD.id,
      'url', OLD.url
    );
  end if;

  insert into public.funding_program_outbox(aggregate_id, event_type, payload)
  values (v_id, v_event, v_payload);
  return coalesce(NEW, OLD);
end;
$$;

drop trigger if exists trg_funding_programs_emit_outbox_ins on public.funding_programs;
create trigger trg_funding_programs_emit_outbox_ins
after insert on public.funding_programs
for each row execute function public.funding_programs_emit_outbox();

drop trigger if exists trg_funding_programs_emit_outbox_upd on public.funding_programs;
create trigger trg_funding_programs_emit_outbox_upd
after update on public.funding_programs
for each row execute function public.funding_programs_emit_outbox();

drop trigger if exists trg_funding_programs_emit_outbox_del on public.funding_programs;
create trigger trg_funding_programs_emit_outbox_del
after delete on public.funding_programs
for each row execute function public.funding_programs_emit_outbox();

-- 3) RPC to claim a batch atomically (FOR UPDATE SKIP LOCKED)
create or replace function public.claim_funding_program_outbox(
  p_limit integer default 100,
  p_max_attempts integer default 10,
  p_stale_seconds integer default 300
)
returns setof public.funding_program_outbox
language plpgsql
security definer
set search_path = ''
as $$
declare
  r public.funding_program_outbox%rowtype;
begin
  for r in
    select * from public.funding_program_outbox
     where processed_at is null
       and (claimed_at is null or claimed_at < (now() - make_interval(secs => p_stale_seconds)))
       and attempts < p_max_attempts
     order by created_at
     limit p_limit
     for update skip locked
  loop
    update public.funding_program_outbox
       set claimed_at = now(), attempts = attempts + 1
     where id = r.id;
    return next r;
  end loop;
  return;
end;
$$;

comment on function public.claim_funding_program_outbox(integer, integer, integer)
  is 'Claims a batch of outbox events to process. Returns the claimed rows.';
