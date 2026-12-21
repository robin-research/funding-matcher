-- Unify the scraper's URL fields into a single ranked `sources` list.
--
-- The scraper schema collapsed three URL concepts (canonical_url scalar,
-- canonical_urls list, sources) into one ranked `source_meta.sources` list where
-- sources[0] is the main program page. This backfills existing rows to that shape
-- WITHOUT re-scraping: it merges the `url` column (old canonical_url) and
-- `source_meta.canonical_urls` into `sources` (deduplicated, main page first), folds
-- the old `split_uncertain` flag into `notes` so the reviewer signal survives, and
-- drops the now-unused keys (canonical_urls, pdf_followed, split_uncertain).
--
-- Idempotent: only rows that still carry one of the old keys are touched, so a repeat
-- run (data:migrate re-applies every file) is a no-op. Freshness rows are NOT touched
-- here — re-run the freshness baseline afterwards to re-anchor on the new sources.

-- Build the unified, ranked, de-duplicated sources array for one row.
-- Order of preference (also the tie-break for dedup): the main page (url column)
-- first, then existing sources in their stored order, then canonical_urls extras.
-- Dedup key is the case-insensitive URL without a trailing slash.
create or replace function public._scrape_unify_sources(sm jsonb, main_url text, prog_name text)
returns jsonb
language sql
immutable
as $func$
  with cand as (
    select 0 as ord, 0::bigint as idx,
           jsonb_build_object(
             'title', coalesce(nullif(prog_name, ''), 'Programmseite'),
             'url', main_url,
             'type', case when main_url ilike '%.pdf' then 'pdf' else 'html' end
           ) as ref
    where coalesce(main_url, '') <> ''
    union all
    select 1, i,
           jsonb_build_object(
             'title', coalesce(nullif(s->>'title', ''), 'Referenz'),
             'url', s->>'url',
             'type', coalesce(nullif(s->>'type', ''),
                              case when s->>'url' ilike '%.pdf' then 'pdf' else 'html' end)
           )
    from jsonb_array_elements(coalesce(sm->'sources', '[]'::jsonb)) with ordinality as e(s, i)
    where coalesce(s->>'url', '') <> ''
    union all
    select 2, i,
           jsonb_build_object(
             'title', coalesce(nullif(c->>'role', ''), 'Referenz'),
             'url', c->>'url',
             'type', case when c->>'url' ilike '%.pdf' then 'pdf' else 'html' end
           )
    from jsonb_array_elements(coalesce(sm->'canonical_urls', '[]'::jsonb)) with ordinality as e(c, i)
    where coalesce(c->>'url', '') <> ''
  ),
  ranked as (
    select ref,
           row_number() over (order by ord, idx) as seq,
           row_number() over (
             partition by lower(rtrim(ref->>'url', '/'))
             order by ord, idx
           ) as rn
    from cand
  )
  select coalesce(jsonb_agg(ref order by seq) filter (where rn = 1), '[]'::jsonb)
  from ranked;
$func$;

update public.funding_programs f
set source_meta =
      (coalesce(f.source_meta, '{}'::jsonb) - 'canonical_urls' - 'pdf_followed' - 'split_uncertain')
      || jsonb_build_object('sources', public._scrape_unify_sources(f.source_meta, f.url, f.name))
      || jsonb_build_object('notes',
           case
             when lower(coalesce(f.source_meta->>'split_uncertain', '')) in ('true', 't', '1')
                  and coalesce(f.source_meta->>'notes', '') not ilike '%Aufteilung unsicher%'
             then btrim(coalesce(f.source_meta->>'notes', '') || ' Aufteilung unsicher — bitte prüfen.')
             else coalesce(f.source_meta->>'notes', '')
           end)
where f.source_meta ?| array['canonical_urls', 'pdf_followed', 'split_uncertain'];

update public.scraped_programs s
set source_meta =
      (coalesce(s.source_meta, '{}'::jsonb) - 'canonical_urls' - 'pdf_followed' - 'split_uncertain')
      || jsonb_build_object('sources', public._scrape_unify_sources(s.source_meta, s.url, s.name))
      || jsonb_build_object('notes',
           case
             when lower(coalesce(s.source_meta->>'split_uncertain', '')) in ('true', 't', '1')
                  and coalesce(s.source_meta->>'notes', '') not ilike '%Aufteilung unsicher%'
             then btrim(coalesce(s.source_meta->>'notes', '') || ' Aufteilung unsicher — bitte prüfen.')
             else coalesce(s.source_meta->>'notes', '')
           end)
where s.source_meta ?| array['canonical_urls', 'pdf_followed', 'split_uncertain'];

drop function if exists public._scrape_unify_sources(jsonb, text, text);
