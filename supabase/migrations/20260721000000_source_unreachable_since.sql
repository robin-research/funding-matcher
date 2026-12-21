-- Per-source „offline seit" timestamp (see docs/freshness-detection.md).
--
-- When a reference goes unreachable we record WHEN (and preserve it while it stays offline; clear it
-- on recovery), so a curator can see at a glance — on hover over the source's „Offline" badge —
-- whether it's a fresh blip or a link that's been dead for weeks (e.g. a moved/retired PDF). Purely
-- informational: it is not part of the freshness signature and does not drive obsolescence.
alter table public.program_source_freshness
  add column if not exists unreachable_since timestamptz;
