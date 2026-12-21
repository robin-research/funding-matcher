-- Change-triage: per-hunk TITLES (see docs/change-triage-agent.md).
--
-- The agent now returns a laconic `title` for EVERY decision (keep / adopt / ignore), not just for
-- the ones that become a rule — so a curator sees at a glance what kind of change a pending hunk is
-- („Trefferzähler der Liste", „Neue Antragsfrist"). Stored per hunk exactly like triage_keep_notes,
-- keyed by diff.hunk_key so it survives other hunks being suppressed (index shifts).
-- Shape: { "<hunk_content_key>": "<2-5 word title>" }.
--
-- Additive: existing rows keep their notes and simply have no titles until the next
-- data:change-triage(:reannotate) run re-judges them; the UI falls back to the @@ header.
alter table public.program_source_freshness
  add column if not exists triage_keep_titles jsonb not null default '{}'::jsonb;
