-- Per-source (per-Referenz) freshness (see docs/freshness-detection.md). The worker now
-- tracks each reference URL individually — its own anchor + content + history + status —
-- and the program-level state on funding_programs is the aggregate. Storing the anchor
-- and last-successful content lets the curator see the *nature* of a change (a git-style
-- diff for HTML, a header delta for PDF).

create table if not exists public.program_source_freshness (
  id uuid primary key default extensions.gen_random_uuid(),
  program_id uuid not null references public.funding_programs(id) on delete cascade,
  url text not null,
  source_type text not null default 'html',   -- 'html' | 'pdf'
  -- permanent anchor: signature + content as of last curation (never pruned)
  anchor_sig text,
  anchor_at timestamptz,
  anchor_content text,                          -- line-normalized HTML text, or PDF header snapshot
  -- last SUCCESSFUL check (skips unreachable/unverifiable)
  last_sig text,
  last_content text,
  last_success_at timestamptz,
  -- rolling per-source log [{"at": iso, "sig": "<hex>|UNREACHABLE|UNVERIFIABLE"}, ...]
  history jsonb not null default '[]'::jsonb,
  status text,                                  -- null(ok) | changed | unstable | unreachable | unverifiable
  method text,                                  -- how last verified: direct | impersonate | island | sgai (else null)
  -- SGAI escalation track (weekly): 'free' = HTTP 6h sweep; 'sgai' = SGAI-managed JS page
  -- (free sweep skips it); 'manual' = SGAI gave up → human-only.
  check_mode text not null default 'free',
  sgai_checked_at timestamptz,                  -- last SGAI attempt (weekly cadence)
  sgai_failures int not null default 0,         -- consecutive SGAI render failures (give-up budget)
  -- curator „harmless" marks: context-anchored rules whose volatile slot is dropped before
  -- hashing so recurring chrome (tickers, opening hours, ...) stops flipping the signature.
  ignore_rules jsonb not null default '[]'::jsonb,
  updated_at timestamptz,
  unique (program_id, url)
);

-- Idempotent for envs that already created the table before these columns existed.
alter table public.program_source_freshness
  add column if not exists method text,
  add column if not exists check_mode text not null default 'free',
  add column if not exists sgai_checked_at timestamptz,
  add column if not exists sgai_failures int not null default 0,
  add column if not exists ignore_rules jsonb not null default '[]'::jsonb;

create index if not exists program_source_freshness_program_idx
  on public.program_source_freshness (program_id);

-- Recompute the program-level freshness aggregate (badge/filters) from the per-source rows.
-- NB: this MUST be idempotent — `data:migrate` re-applies every migration on each run (no
-- tracking table). An earlier version blindly reset these columns to NULL here, which re-fired
-- on every migrate and wiped source_checked_at → every program read „Ausstehend" and „Geprüft"
-- went empty (the per-source grid/history in program_source_freshness was untouched, which is
-- why it survived). Deriving the aggregate from program_source_freshness is safe to re-run and
-- self-heals: worst-of the per-source status, obsolete iff any source changed, last-checked =
-- the newest per-source write. Programs with no per-source rows are left as-is.
with agg as (
  select
    program_id,
    max(coalesce(updated_at, last_success_at, anchor_at)) as checked_at,
    bool_or(status = 'changed')      as any_changed,
    bool_or(status = 'unreachable')  as any_unreachable,
    bool_or(status = 'unverifiable') as any_unverifiable
  from public.program_source_freshness
  group by program_id
)
update public.funding_programs f set
  source_checked_at   = agg.checked_at,
  is_obsolete         = coalesce(agg.any_changed, false),
  source_check_status = case
                          when agg.any_changed      then 'changed'
                          when agg.any_unreachable  then 'unreachable'
                          when agg.any_unverifiable then 'unverifiable'
                          else null
                        end,
  source_changed_at   = case
                          when agg.any_changed then coalesce(f.source_changed_at, agg.checked_at)
                          else f.source_changed_at
                        end
from agg
where f.id = agg.program_id;

-- Drop the aggregate grid columns: the program level is now just the worst-of the
-- per-source status (badge + filters). Per-reference grids/diffs live in the opened card.
alter table public.funding_programs
  drop column if exists content_anchor,
  drop column if exists content_anchor_at,
  drop column if exists content_history;
