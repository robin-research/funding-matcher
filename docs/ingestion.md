# Funding-program ingestion (scraper)

The ingestion subsystem is the **front-end that fills `funding_programs`** from funder
URLs. A LangGraph agent scrapes a program into structured German Markdown; a worker
writes it to a staging table; **code + tags are generated at review time**; a curator reviews
and promotes it into `funding_programs`.

**Promotion is a pure copy of the reviewed artifacts, not a re-generation.** It copies the
review-time `generated_code`/`tags`/`themes` and stamps `code_generated_at`/`tags_extracted_at`
so the codegen/tagging triggers **skip** — what the curator approved is final. Writing
`description` still fires the vectorstore outbox → re-embed. (A later `update_program` description
edit re-fires all three, because there's no approved artifact to preserve then.) See
[design-decisions.md](design-decisions.md) I1 for the reasoning.

## Pipeline

```
scrape_jobs (curator enqueues URL-sets via /admin or POST /ingest/jobs)
  → scrape-worker claims a job, runs the LangGraph scraper agent
  → scraped_programs (staging); an INSERT trigger enqueues review-time codegen + tagging
    (outbox events with payload.target='scraped_program' → written back to the staging row)
  → job held 'generating' until all its rows finish code/tags, then 'done'
  → curator reviews (edits, picks new-vs-update target) and promotes
  → POST /ingest/promote → INSERT/UPDATE funding_programs (copies artifacts, stamps to skip
    re-codegen/re-tag; re-embed fires)
```

## Components

| Piece | Location | Role |
|-------|----------|------|
| Scraper agent | `src/assistants/scraper/` | LangGraph ReAct agent over ScrapeGraph (SGAI) tools; URLs → `list[ScrapedProgram]`. See [the package README](../src/assistants/scraper/README.md). |
| Worker | `src/ingestion/worker.py` | Claims `scrape_jobs`, runs the agent, writes results to `scraped_programs`. `python -m src.ingestion.worker`. |
| Repo | `src/ingestion/repo.py` | Data access for jobs / staging / promotion (sync Supabase, mirrors `programs_repo`). |
| API | `src/api/routers/ingest.py` | The `/ingest/*` endpoints. |
| Worker service | `docker-compose.scrape-worker.yaml` | Reuses the `robin-matcher` image; command `python -m src.ingestion.worker`. |
| Admin UI | `web-ui` `/admin` route | Enqueue jobs, watch the live job list, review → promote/reject. |

## Data model

The agent emits `list[ScrapedProgram]` (one program, or several for a source page that
splits). The Markdown body is the `description`; everything else is metadata.

**Mapping to `funding_programs` at promotion:**

| ScrapedProgram | funding_programs |
|----------------|------------------|
| `name` | `name` |
| `organization` | `organization` |
| `canonical_url` | `url` |
| `description` (Markdown body) | `description` |
| `group_id`, `language` | `group_id`, `language` |
| `provided_urls`, `sources`, `notes` | `source_meta` (JSONB) — what the worker actually persists (`_program_to_row`) |

`group_id`, `language` and `source_meta` were added to `funding_programs` by migration
`20260603000000_add_scrape_ingestion.sql`. They are **nullable and additive** — no
existing reader/trigger references them, so seeded programs are unaffected.

The Markdown body always starts with a consistent `## Kurzbeschreibung` section (a 1–3
sentence intro), then the other `##` sections (Überblick, Ziele, Wer/Was wird gefördert,
Förderhöhe, Voraussetzungen, Frist, Antragstellung, Hintergrund). The consistent heading
keeps that intro independently extractable; the search UI hides just that one heading.

## Identity (new vs. update)

Identity is a **deliberate curator decision at promotion**, not an automatic key:
`promotion_target = null` creates a new program; a `funding_programs.id` updates that
program. There is intentionally no unique constraint enforcing this. The new-program id
is `uuidv5(url | name)` (the `funding_programs_set_id` trigger, migration
`20260423000000`); `repo.promote()` mirrors that in Python and returns a 409 if a new
insert collides (so the curator promotes as an update instead).

## Tables (migration `20260603000000`)

- **`scrape_jobs`** — the input queue. `provided_urls JSONB` (`[{url, comment?}]`),
  `dataset`, `tier` (`sparsam|standard|gruendlich` — the scrape budget), `status`
  (`queued|claimed|generating|done|error`), `requested_by`, `attempts`, `error`,
  `result_count`, timestamps. A claimed job goes **`generating`** while its staged rows finish
  review-time code/tags, then `done`. Claimed atomically via `claim_scrape_jobs` (`FOR UPDATE
  SKIP LOCKED`).
- **`scraped_programs`** — staging. The `ScrapedProgram` columns + `source_meta` +
  `review_status` (`pending|approved|rejected`) + `promotion_target` + `promoted_program_id` +
  reviewer/timestamps + generation state (`code_status`/`code_error`, `tags_status`/`tags_error`,
  `generated_code`/`generated_tags`/`generated_themes`). An **INSERT trigger**
  (`scraped_programs_autogen`, migration `20260629000000`) enqueues codegen + tagging so the same
  workers generate artifacts **at review time** and write them back here.

## Endpoints (`/ingest`)

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/ingest/jobs` | Enqueue a job: `{provided_urls: [{url, comment?}], dataset, tier?, requested_by?}`. |
| `GET` | `/ingest/jobs` | Recent jobs + status (drives the live "Aufträge" list). |
| `GET` | `/ingest/staging` | Staged programs (`?review_status=pending&dataset=&limit=`). |
| `GET` | `/ingest/staging/{id}` | One staged program with full body + `source_meta` + generation state. |
| `POST` | `/ingest/staging/{id}/generate` | (Re-)trigger review-time code/tag generation for a staged row. |
| `GET` | `/ingest/duplicates` | Suspected duplicates of a staged program (shared reference URL — see below). |
| `POST` | `/ingest/promote` | Approve + write to `funding_programs` (`{staging_id, promotion_target?, reviewer?, overrides?}`). |
| `POST` | `/ingest/promote-all` | Promote every pending row (each as a new program). |
| `POST` | `/ingest/reject` | Reject a staged program. |
| `GET` `PATCH` `DELETE` | `/ingest/programs`, `/ingest/programs/{id}` | Browse/search (with `sort`), edit, delete live programs. |
| `POST` `DELETE` | `/ingest/programs/{id}/sources/{ignore,resolve,apply}` | The curator freshness surface — see [curator-change-review.md](curator-change-review.md). |

**Duplicate detection.** `find_duplicate_programs` (surfaced by `/ingest/duplicates`) flags an
existing program that shares **any** normalized reference URL with the staged one (canonical `url` +
`source_meta` urls). Advisory only — the curator still chooses new-vs-update. It's an in-process
scan of the dataset (adequate for corpora of a few thousand programs).

## Worker behaviour & reliability

- **Low concurrency** (`SCRAPE_WORKER_BATCH=1` default) — the ScrapeGraph rate limit, not
  CPU, is the constraint. The agent's tools also throttle between fetches.
- **Reasoning LLM:** `google/gemini-3.1-flash-lite` via OpenRouter (config in
  `src/assistants/scraper/config.yaml`), with `max_retries` + provider `allow_fallbacks`
  to ride out transient upstream **429 rate limits**. **ScrapeGraph** is the separate
  fetch/extract backend (key `SGAI_API_KEY`).
- **Per-job timeout** (`SCRAPE_JOB_TIMEOUT_S`, 240s; SIGALRM, Unix only) so a hung /
  rate-limited LLM call can't keep a job `claimed` forever.
- **Backoff on error:** a failed job keeps `claimed_at`, so it is only re-claimed (retried)
  after the stale window (`SCRAPE_CLAIM_STALE_S`, 600s) — no tight retry loop hammering the
  provider — until `p_max_attempts`, then it stays `error`.

> **Rate limits:** the free shared Google quota on OpenRouter (`is_byok:false`) will
> throttle bursty scraping. The durable fix is to add your own Google AI Studio key in
> **OpenRouter → Settings → Integrations** (BYOK) so calls use your own quota; the code
> only makes 429s graceful.

## Operations

```bash
# logs / restart the worker (reuses the robin-matcher image; no --build)
docker logs -f scrape-worker
docker compose -f docker-compose.scrape-worker.yaml up -d

# enqueue + review + promote via the API (or use the /admin UI)
curl -X POST localhost:8030/ingest/jobs -H "Content-Type: application/json" \
  -d '{"provided_urls":[{"url":"https://www.example.de/foerderung/","comment":"Hauptseite"}],"dataset":"default"}'
curl "localhost:8030/ingest/staging?review_status=pending"
curl -X POST localhost:8030/ingest/promote -H "Content-Type: application/json" \
  -d '{"staging_id":"<id>","promotion_target":null,"reviewer":"me@example.org"}'
```

The schema comes with the regular migrations (`supabase db reset` re-applies them all). The
worker reuses the `robin-matcher` image built by the dev scripts — no separate build.

## Tests

`tests/unit/ingestion/test_scraper_pipeline.py` — no-network unit tests for the output
schema, the graph routing/recovery helpers, the worker's staging-row mapping, and the
`uuidv5(url|name)` id helper.
