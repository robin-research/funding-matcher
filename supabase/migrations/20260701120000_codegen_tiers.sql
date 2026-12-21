-- Carry the pipeline tier onto the records the (decoupled, async) formalizer reads,
-- so code generation honours the same tier as scraping. One tier per program:
--   scrape_jobs.tier → scraped_programs.tier (worker) → funding_programs.tier (promote)
-- Anything without an explicit tier defaults to 'sparsam' — today's behaviour, the floor.

-- 1) Tier columns. Staging defaults to 'standard' (the default Auftrag); live programs
--    default to 'sparsam' so seeded/legacy rows keep exactly the current codegen.
alter table public.scraped_programs
  add column if not exists tier text not null default 'standard'
    check (tier in ('sparsam', 'standard', 'gruendlich'));

alter table public.funding_programs
  add column if not exists tier text not null default 'sparsam'
    check (tier in ('sparsam', 'standard', 'gruendlich'));

-- 2) funding_programs codegen emit — same guards as before, now carrying `tier`
--    (INSERT = seed/promote-without-marker; UPDATE = a genuine description edit).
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
    if NEW.code_generated_at is not null then
      return NEW;  -- pre-generated at review → do not regenerate on promote
    end if;
    v_event := 'insert';
    v_id := NEW.id;
    v_payload := jsonb_build_object(
      'id', NEW.id,
      'description', NEW.description,
      'code', NEW.code,
      'tier', coalesce(NEW.tier, 'sparsam')
    );
  elsif (tg_op = 'UPDATE') then
    if NEW.description is distinct from OLD.description
       and NEW.code_generated_at is not distinct from OLD.code_generated_at then
      v_event := 'update';
      v_id := NEW.id;
      v_payload := jsonb_build_object(
        'id', NEW.id,
        'description', NEW.description,
        'code', NEW.code,
        'tier', coalesce(NEW.tier, 'sparsam')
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

-- 3) Staging auto-gen — carry the staged row's tier into the codegen payload so
--    review-time generation uses the Auftrag's tier. Tagging is not tiered.
create or replace function public.scraped_programs_autogen()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  update public.scraped_programs
     set code_status = 'running', tags_status = 'running', generated_at = now()
   where id = NEW.id;

  insert into public.program_codegen_outbox(aggregate_id, event_type, payload)
  values (NEW.id, 'insert', jsonb_build_object(
    'id', NEW.id, 'description', NEW.description, 'target', 'scraped_program',
    'tier', coalesce(NEW.tier, 'sparsam')));

  insert into public.program_tagging_outbox(aggregate_id, event_type, payload)
  values (NEW.id, 'insert', jsonb_build_object(
    'id', NEW.id, 'name', NEW.name, 'url', NEW.url,
    'description', NEW.description, 'dataset', NEW.dataset, 'target', 'scraped_program'));

  return NEW;
end;
$$;
