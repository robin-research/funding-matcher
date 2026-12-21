-- Rescrape traceability (see docs/rescraper.md).
--
-- Closes the loop between a source change and the description change it caused:
--   1) a `title` on each description revision — shown next to the note in „Beschreibungs-Verlauf".
--   2) a per-source `rescrape_log` — symmetric to `adopted_log`: the hunks a rescrape CONSUMED and
--      how it resolved them (outcome + a link to the description revision). Without this, an
--      `updated`/`no_change_needed` re-anchors the source and the kept hunks vanish from its card;
--      the log keeps them as an auditable „Bearbeitete Änderungen" trail.

alter table public.funding_program_revisions
  add column if not exists title text;

alter table public.program_source_freshness
  add column if not exists rescrape_log jsonb not null default '[]'::jsonb;
