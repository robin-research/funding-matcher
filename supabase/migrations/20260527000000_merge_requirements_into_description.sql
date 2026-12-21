-- Merge `requirements` into `description` and drop the column.
--
-- Background: we kept two columns (description = narrative, requirements = rules
-- consumed by the formalizer). For curation simplicity and because external data
-- sources rarely arrive pre-split, we collapse to a single `description` field.
-- GLiNER tags + theme classification continue to provide the structured layer
-- for chips and filters.
--
-- Downstream effects:
--   * outbox-vectorstore: still embeds description only; embedded text is now
--     longer. Re-embed via data:full-reset after applying.
--   * outbox-codegen: trigger now watches description-distinct (was
--     requirements-distinct). Payload field renamed to "description".
--   * outbox-tagger: unchanged (was already watching description).

-- 1) Backfill: append requirements to description with a blank-line separator.
--    Skip rows where either side is empty so we don't introduce stray separators.
--
--    Guarded on the column still existing: `data:migrate` re-applies every migration on every
--    run (there is no tracking table), and step 3 below drops `requirements`. On the second run
--    this statement would otherwise fail with `column "requirements" does not exist` — a
--    one-time data migration has to be made re-runnable, unlike the DDL around it which is
--    already `if [not] exists`. On a fresh database the column exists (it is in the original
--    CREATE TABLE) and the backfill runs exactly as before.
do $migrate_requirements$
begin
  if exists (
    select 1 from information_schema.columns
    where table_schema = 'public'
      and table_name = 'funding_programs'
      and column_name = 'requirements'
  ) then
    update public.funding_programs
       set description = case
         when coalesce(requirements, '') = '' then description
         when coalesce(description, '')  = '' then requirements
         else description || E'\n\n' || requirements
       end
     where requirements is not null;
  end if;
end
$migrate_requirements$;

-- 2) Triggers have to be replaced BEFORE dropping the column, because the old
--    functions reference NEW.requirements / OLD.requirements directly.

-- 2a) Outbox-vectorstore trigger: drop requirements from payload.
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
      'code', NEW.code,
      'dataset', NEW.dataset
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
      'code', NEW.code,
      'dataset', NEW.dataset
    );
  elsif (tg_op = 'DELETE') then
    v_event := 'delete';
    v_id := OLD.id;
    v_payload := jsonb_build_object(
      'id', OLD.id,
      'url', OLD.url,
      'dataset', OLD.dataset
    );
  end if;

  insert into public.funding_program_outbox(aggregate_id, event_type, payload)
  values (v_id, v_event, v_payload);
  return coalesce(NEW, OLD);
end;
$$;

-- 2b) Codegen trigger: payload field now "description", UPDATE condition now
--     watches description (was requirements). Loop-prevention against code
--     writes still works because we compare description IS DISTINCT FROM.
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
      'description', NEW.description,
      'code', NEW.code
    );
  elsif (tg_op = 'UPDATE') then
    if NEW.description is distinct from OLD.description then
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

-- 3) Drop the column.
alter table public.funding_programs
  drop column if exists requirements;
