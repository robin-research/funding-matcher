# Program Tagging (GLiNER)

`outbox-tagger` is one of the three outbox workers (with `outbox-vectorstore` and
`outbox-codegen`). It runs a schema-driven NER + classification model
([GLiNER2](https://github.com/fastino-ai/GLiNER2)) on each
`funding_programs.description` and writes structured tags back into the row.
Themes drive UI chips and the third-stage filter; NER spans drive inline
highlights in the expanded card view.

It also runs at **review time** on staging rows: an event with `payload.target='scraped_program'`
(enqueued by `generate_staging`) tags a `scraped_programs` row so the curator sees tags before
promotion — promotion then copies them (see [ingestion.md](ingestion.md)).

Design in brief:

- **Two thresholds.** Themes are stored when the model scores them above a permissive
  threshold (0.5, set per label set in `taxonomy.yaml`), so filtering keeps recall. The UI shows a
  theme as a chip on the program card only above 0.9 (`THEME_CHIP_THRESHOLD` in
  `web-ui/src/components/ProgramCard.tsx`), so the card stays precise.
- **Chunking.** Descriptions are split into chunks of at most 1500 tokens without overlap
  (`config.py`). With overlap, LangChain's splitter reports unreliable offsets, which would shift
  the highlighted spans.
- **German labels.** Label descriptions are written in German, matching the program texts.

## Data model

Columns on `public.funding_programs` (migration
`supabase/migrations/20260526000000_add_program_tagging_outbox.sql`):

| Column | Type | Purpose |
|---|---|---|
| `tags` | `jsonb` | Full structured extraction (entity lists with `start`/`end`/`confidence` + theme labels with confidences). Drives body highlights and chip filtering. |
| `themes` | `text[]` | Denormalized flat list of theme labels (GIN-indexed). Used by `WHERE 'theme_x' = ANY(themes)`-style filter queries. |
| `tags_schema_version` | `text` | Stamped at extraction time. Bump-and-rescan workflow below. |
| `tags_extracted_at` | `timestamptz` | When the worker last wrote tags for this row. |

The `tags` JSONB has the shape:

```json
{
  "funding_amount": [{"text": "1.000 €", "confidence": 0.99, "start": 1234, "end": 1240}],
  "important_dates": [...],
  "target_region": [...],
  "eligible_applicant": [...],
  "theme": [{"label": "kinder_und_jugend", "confidence": 0.99}, ...]
}
```

## Worker pipeline

```
INSERT/UPDATE funding_programs
       │
       │  trigger: program_tagging_emit_outbox()
       │  (fires on INSERT or when description changes)
       ▼
program_tagging_outbox  ──claim_program_tagging_outbox()──►  outbox-tagger
                                                                  │
                                                                  ▼
                                                   GLiNER2.extract(description)
                                                                  │
                                                                  ▼
                                                   funding_programs.{tags, themes,
                                                                    tags_schema_version,
                                                                    tags_extracted_at}
```

The trigger function is conditional on `NEW.description IS DISTINCT FROM
OLD.description` so that codegen writes (`code` column) and the tagger's own
writes (`tags`, `themes`) do not feedback-loop into new tagging events.

## Why a separate worker

GLiNER pins ~1.3 GiB resident memory and per-program inference is ~3-10 s on
CPU. Folding it into `outbox-vectorstore` would entangle two very different
failure modes — a slow extraction would stall embeddings, and one OOM would
take both consumers down. Independent containers mean either can be restarted
without affecting the other.

The worker is **single-threaded sequential by design**: GLiNER on CPU uses all
cores within one call, and (in our measurements) batching is *slower* than
sequential at the 600-1400-token range typical of program descriptions because of
padding waste.

## Configuration

Defaults baked into `docker-compose.outbox-tagger.yaml`:

| Env | Default | Notes |
|---|---|---|
| `OUTBOX_POLL_INTERVAL` | `5.0` | Longer than the other workers — inference is slow, no point polling fast. |
| `OUTBOX_BATCH_SIZE` | `4` | Small so one slow program doesn't block the others; failures retry fast. |
| `mem_limit` | `2g` | Resident model is ~1.3 GiB. |

The HF model is pre-fetched into the image at build time so cold-start does not
re-download ~800 MB on every restart. The pinned revision SHA lives in
`outbox-tagger/outbox_worker/funding_extraction/config.py` (`DEFAULT_MODEL_REVISION`).
Bump it only after re-checking extraction quality; the maintainer
(fastino-ai) can push new weights to the same repo name silently.

## Taxonomy

Editable without code changes at
`outbox-tagger/outbox_worker/funding_extraction/taxonomy.yaml`. Four NER
entity types and 17 multi-label themes, all with German descriptions
(German descriptions fit the German program texts better than English ones). To change extraction
semantics, edit YAML and bump `SCHEMA_VERSION` in `config.py`, then run the
re-extraction CLI.

A single taxonomy is shared across all datasets (`default`, `scraped`, …) by
design: the funding-program genres are similar enough that one set of
descriptions and thresholds works for all of them.

## Re-extraction on schema bumps

```bash
# Dry run: just report how many rows would be re-enqueued
uv run python scripts/reenqueue_stale_tags.py --dry-run

# Actually enqueue them — outbox-tagger drains the queue
uv run python scripts/reenqueue_stale_tags.py
```

The script reads the current `SCHEMA_VERSION` directly from the worker's
config module, scans `funding_programs` for rows where
`tags_schema_version` differs, and inserts an event into
`program_tagging_outbox` per stale row. The worker processes them like any
other event.

## API surface

`FundingProgramListing` (search response) and `ProgramDetail` (detail fetch)
both carry the new `tags` and `themes` fields. No new endpoints — the existing
`/matching/search` and `/programs/{id}` responses include them automatically
when the worker has populated them. Until then, the fields are `null`.

## UI surface

`web-ui/src/components/ProgramCard.tsx`:

- **Card surface**: theme chips for any theme with confidence ≥ 0.9, capped at
  3. Sourced from `programData.tags.theme`, not from the flat `themes` column.
- **Expanded view**: `HighlightedDescription` walks the description string and
  wraps spans with `start`/`end` offsets in colored highlights (green = amount,
  orange = date, purple = region, teal = applicant).

## Quick checks

```bash
# Worker logs
docker logs -f outbox-tagger

# Pending tagging jobs
psql -c "select count(*) from program_tagging_outbox where processed_at is null;"

# Tagging coverage
psql -c "select tags_schema_version, count(*) from funding_programs group by 1;"

# Programs filtered by theme (uses the GIN index)
psql -c "select count(*) from funding_programs where 'kinder_und_jugend' = any(themes);"
```
