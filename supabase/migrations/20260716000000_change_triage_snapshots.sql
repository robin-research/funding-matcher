-- Change-triage v2: recurrence trail + adopt audit (see docs/change-triage-agent.md).
--
-- content_snapshots: a bounded ring buffer of the last few CHANGED `last_content` values, newest
-- last. Pure observation of the page over time — it is the trail the triage agent reads to tell a
-- RECURRING change (a counter/date/stat that takes a different value each check → ignore) from a
-- ONE-TIME change (changed once and stuck → adopt). Never cleared by a re-baseline or by
-- clear-suppression-rules. Shape: [{ "at": iso, "sig": text, "content": text }, ...].
--
-- adopted_log: audit trail of adopted (Übernehmen) changes for the „Übernommene Änderungen“ card
-- section — by the user or the agent. Display/audit only; does NOT drive recurrence. Shape:
-- [{ "at": iso, "by": "user"|"agent", "region_key": text|null, "before": [text], "after": [text],
--   "title": text|null, "note": text|null }, ...].
alter table public.program_source_freshness
  add column if not exists content_snapshots jsonb not null default '[]'::jsonb,
  add column if not exists adopted_log jsonb not null default '[]'::jsonb;
