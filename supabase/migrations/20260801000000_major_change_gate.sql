-- Major-change gate (human-in-the-loop for drastic source changes). See docs/design-decisions.md R11.
--
-- A source change is "major" when most of the KNOWN-GOOD content disappeared (deletion ratio over a
-- high threshold) — the signature of a site redesign or a hijack/defacement, but NOT of a large
-- ADDITION (adding a news section deletes nothing). Such a change is NOT auto-triaged/rescraped:
-- instead the program is frozen (old content keeps serving) and routed to the „Handlungsbedarf"
-- (action-required) queue for an explicit human approve/dismiss decision.
--
-- program_source_freshness.major_change_at — set when a major change settles on a source; cleared on
-- approve/dismiss/re-anchor. A program with any non-null, non-deleted major_change_at source is gated.

alter table public.program_source_freshness
  add column if not exists major_change_at timestamptz;

create index if not exists program_source_freshness_major_idx
  on public.program_source_freshness (program_id)
  where major_change_at is not null and deleted_at is null;
