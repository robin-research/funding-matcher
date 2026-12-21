-- Change-triage agent state (see docs/change-triage-agent.md). The agent auto-triages the
-- freshness obsolete queue: it judges each Veraltet source's diff per hunk and adds Ignore
-- rules for the harmless ones (exactly as a curator would), leaving meaningful changes for a
-- human. Two per-source columns support it:
--   * triage_sig       — hash of the diff the agent last judged; lets a run skip a still-Veraltet
--                        source whose diff hasn't changed (no re-burning tokens on a change it
--                        correctly kept). Stamped even when nothing was ignored.
--   * triage_dismissed — ids of agent-made rules a curator later deleted; the agent never
--                        re-adds a dismissed id, so a later run cannot fight a human override.

alter table public.program_source_freshness
  add column if not exists triage_sig text,
  add column if not exists triage_dismissed jsonb not null default '[]'::jsonb;
