-- Outbox for code-generation worker: emits when funding_programs is inserted or when requirements changes.

create extension if not exists pgcrypto;

create table if not exists public.program_codegen_outbox (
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

create index if not exists program_codegen_outbox_created_at_idx
  on public.program_codegen_outbox (created_at);

create index if not exists program_codegen_outbox_unprocessed_idx
  on public.program_codegen_outbox (processed_at)
  where processed_at is null;

-- Trigger function: insert events on INSERT; on UPDATE only when requirements changed (avoid loops on code updates)
create or replace function public.program_codegen_emit_outbox()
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
      'requirements', NEW.requirements,
      'code', NEW.code
    );
  elsif (tg_op = 'UPDATE') then
    -- Only emit if requirements changed
    if NEW.requirements is distinct from OLD.requirements then
      v_event := 'update';
      v_id := NEW.id;
      v_payload := jsonb_build_object(
        'id', NEW.id,
        'requirements', NEW.requirements,
        'code', NEW.code
      );
    else
      return NEW;
    end if;
  else
    return NEW;
  end if;

  insert into public.program_codegen_outbox(aggregate_id, event_type, payload)
  values (v_id, v_event, v_payload);
  return NEW;
end;
$$;

drop trigger if exists trg_program_codegen_emit_outbox_ins on public.funding_programs;
create trigger trg_program_codegen_emit_outbox_ins
after insert on public.funding_programs
for each row execute function public.program_codegen_emit_outbox();

drop trigger if exists trg_program_codegen_emit_outbox_upd on public.funding_programs;
create trigger trg_program_codegen_emit_outbox_upd
after update on public.funding_programs
for each row execute function public.program_codegen_emit_outbox();

-- RPC to claim a batch from program_codegen_outbox
create or replace function public.claim_program_codegen_outbox(
  p_limit integer default 100,
  p_max_attempts integer default 10,
  p_stale_seconds integer default 300
)
returns setof public.program_codegen_outbox
language plpgsql
security definer
set search_path = ''
as $$
declare
  r public.program_codegen_outbox%rowtype;
begin
  for r in
    select * from public.program_codegen_outbox
     where processed_at is null
       and (claimed_at is null or claimed_at < (now() - make_interval(secs => p_stale_seconds)))
       and attempts < p_max_attempts
     order by created_at
     limit p_limit
     for update skip locked
  loop
    update public.program_codegen_outbox
       set claimed_at = now(), attempts = attempts + 1
     where id = r.id;
    return next r;
  end loop;
  return;
end;
$$;

comment on function public.claim_program_codegen_outbox(integer, integer, integer)
  is 'Claims a batch of program codegen outbox events.';
