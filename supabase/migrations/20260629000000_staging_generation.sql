-- Review-time generation (Slice B): generate eligibility code + tags while a
-- program is still in staging, so the curator reviews them BEFORE promotion.
--
-- Model: promotion becomes a pure copy. The post-insert codegen/tagging workers
-- must NOT re-run for promoted rows (the artifacts were already reviewed — even an
-- empty set is a deliberate "approved without"). We distinguish a *promoted* insert
-- (markers stamped → skip) from a *seed* insert (markers NULL → generate), so the
-- dev/CI seed path keeps working unchanged.

-- 1) Staging gets its own generation slots (mirrors funding_programs' code/tags).
--    Codegen and tagging run in separate workers, so each tracks its own status
--    (a single shared status would race between the two writers).
alter table public.scraped_programs
  add column if not exists generated_code text,
  add column if not exists generated_tags jsonb,
  add column if not exists generated_themes text[],
  add column if not exists code_status text not null default 'idle'
    check (code_status in ('idle','running','done','error')),
  add column if not exists code_error text,
  add column if not exists tags_status text not null default 'idle'
    check (tags_status in ('idle','running','done','error')),
  add column if not exists tags_error text,
  add column if not exists generated_at timestamptz;

-- 2) funding_programs gets a codegen "done" marker (tagging already has
--    tags_extracted_at). Set on promote (pure copy) and by the codegen worker.
alter table public.funding_programs
  add column if not exists code_generated_at timestamptz;

-- 3) Codegen emit: on INSERT, skip when code_generated_at is already set
--    (promoted/finalized row). Seed inserts leave it NULL → still generate.
--    UPDATE path unchanged (re-generate on description change; loop-safe).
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
      'code', NEW.code
    );
  elsif (tg_op = 'UPDATE') then
    -- Regenerate only on a genuine description edit (e.g. the admin edit panel).
    -- A promote-as-update carries reviewed code AND stamps code_generated_at in
    -- the same UPDATE → the marker changes → skip (use the reviewed code).
    if NEW.description is distinct from OLD.description
       and NEW.code_generated_at is not distinct from OLD.code_generated_at then
      v_event := 'update';
      v_id := NEW.id;
      v_payload := jsonb_build_object(
        'id', NEW.id,
        'description', NEW.description,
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

-- 4) Tagging emit: same guard on tags_extracted_at.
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
    if NEW.tags_extracted_at is not null then
      return NEW;  -- pre-generated at review → do not re-tag on promote
    end if;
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
    -- Regenerate only on a genuine description edit; a promote-as-update stamps
    -- tags_extracted_at in the same UPDATE → marker changes → skip (use reviewed).
    if NEW.description is distinct from OLD.description
       and NEW.tags_extracted_at is not distinct from OLD.tags_extracted_at then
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

-- 5) Auto-generate on staging: when a program is scraped into staging, kick off
--    code + tag generation automatically (no "Generieren" click needed) so the
--    artifacts are ready for review by default. Manual re-generation still works.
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
    'id', NEW.id, 'description', NEW.description, 'target', 'scraped_program'));

  insert into public.program_tagging_outbox(aggregate_id, event_type, payload)
  values (NEW.id, 'insert', jsonb_build_object(
    'id', NEW.id, 'name', NEW.name, 'url', NEW.url,
    'description', NEW.description, 'dataset', NEW.dataset, 'target', 'scraped_program'));

  return NEW;
end;
$$;

drop trigger if exists trg_scraped_programs_autogen on public.scraped_programs;
create trigger trg_scraped_programs_autogen
after insert on public.scraped_programs
for each row execute function public.scraped_programs_autogen();

-- 6) A scrape job stays 'generating' between scrape-complete and generation-done,
--    so it isn't shown "Fertig" before its code/tags are ready for review.
alter table public.scrape_jobs drop constraint if exists scrape_jobs_status_check;
alter table public.scrape_jobs add constraint scrape_jobs_status_check
  check (status in ('queued','claimed','generating','done','error'));
