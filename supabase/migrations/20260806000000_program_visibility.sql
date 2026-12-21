-- Program visibility.
--
-- A program can be present, curated and monitored without being fit to serve: the scraper found
-- content but could not attribute it safely (`needs_human`), or gave up entirely. Discarding those
-- records loses real information (the sources, the process log, the freshness history); serving
-- them pollutes search. So they are KEPT and HIDDEN: invisible to every search path, fully visible
-- and editable in the admin panel, and still monitored by the freshness/triage/rescraper chain —
-- a dead link coming back is exactly the signal that lets a curator un-hide the program.
--
-- Visibility is curator-owned. The rescraper never sets it; when it cannot judge a change it
-- returns `needs_human` and leaves the decision to a person.

alter table public.funding_programs
  add column if not exists hidden boolean not null default false;

-- Search reads are always dataset-scoped and visible-only.
create index if not exists funding_programs_visible_idx
  on public.funding_programs (dataset)
  where hidden = false;

-- Backfill: hide what the scraper itself flagged as not-servable. `source_meta.status` is the
-- agent's own verdict, written at promote/seed time. Idempotent — only ever flips false → true,
-- so a curator's manual un-hide is never undone by a re-run of this migration.
update public.funding_programs
set hidden = true
where hidden = false
  and (
    source_meta->>'status' = 'needs_human'
    or source_meta->>'status' like 'gave-up%'
  );

-- The outbox payload gains `hidden` so the vectorstore worker can drop a hidden program's vector
-- instead of indexing it. The UPDATE branch already fires on every update, so flipping `hidden`
-- emits an event by itself — no extra trigger needed.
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
      'dataset', NEW.dataset,
      'hidden', NEW.hidden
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
      'dataset', NEW.dataset,
      'hidden', NEW.hidden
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
