-- Change-triage agent: per-source „keep“ annotations (see docs/change-triage-agent.md).
-- When the agent leaves a change for a human it records WHAT it thinks the meaningful change is
-- (keyed by hunk content, so it survives other hunks being suppressed). The freshness card shows
-- this next to each diff hunk's „Ansehen“ button, pointing the curator straight at the likely
-- real change. Shape: { "<hunk_content_key>": "<one-line note>" }.
alter table public.program_source_freshness
  add column if not exists triage_keep_notes jsonb not null default '{}'::jsonb;
