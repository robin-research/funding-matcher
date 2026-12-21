-- Migration: Create funding_programs table
-- Uses uuid v5 derived from URL when id is not provided; falls back to gen_random_uuid().

-- Ensure required extensions are available
create extension if not exists "uuid-ossp";
create extension if not exists pgcrypto;

-- Table definition
create table if not exists public.funding_programs (
  id uuid primary key,
  created_at timestamptz not null default now(),
  name text not null,
  organization text not null,
  url text not null,
  description text,
  requirements text,
  code text
);

-- Basic indexes (URL may be any text; no format check constraint)

-- NOTE: this file used to create `unique index funding_programs_url_uidx on (lower(url))`.
-- 20260423000000_relax_url_uniqueness.sql drops it again — several programs can legitimately
-- share one overview-page URL (the id is uuidv5(url|name), not the url alone). Because this
-- repo re-applies EVERY migration on every `data:migrate` run (there is no tracking table), a
-- create-here/drop-later pair is NOT re-runnable: on a populated database the index no longer
-- exists, so `if not exists` does not help, and the CREATE fails on exactly the duplicate URLs
-- the later migration exists to permit. It had no effect on the final schema, so it is removed
-- rather than guarded. (The DROP INDEX IF EXISTS in 20260423 stays, to clean up any database
-- still carrying the index from an older run.)

-- Trigger to assign UUID v5 based on URL if id is not provided
create or replace function public.funding_programs_set_id()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if NEW.id is null then
    if NEW.url is not null then
      NEW.id := extensions.uuid_generate_v5(extensions.uuid_ns_url(), NEW.url::text);
    else
      NEW.id := extensions.gen_random_uuid();
    end if;
  end if;
  return NEW;
end;
$$;

drop trigger if exists trg_funding_programs_set_id on public.funding_programs;
create trigger trg_funding_programs_set_id
before insert on public.funding_programs
for each row execute function public.funding_programs_set_id();

-- Enable Row Level Security (adjust policies per your auth model)
alter table public.funding_programs enable row level security;

-- Example policies (commented out). Tailor to your needs.
-- create policy "Allow read for all" on public.funding_programs
--   for select using (true);
-- create policy "Allow insert for service role only" on public.funding_programs
--   for insert with check (auth.role() = 'service_role');
