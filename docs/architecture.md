# Architecture

How ROBIN matches project ideas against funding programs and keeps its program data current.

## Data Flow

```mermaid
flowchart LR
    U["Project idea<br/>(text + attachments)"] --> X["Extractor<br/>text → Project"]
    X --> R["Retriever<br/>Milvus dense + BM25"]
    R --> C["Conformance check<br/>generated code in<br/>sandboxed runners"]
    C --> K["Ranker"] --> O["Ranked programs<br/>+ eligibility reasons"]

    subgraph data["Program data (Supabase / Postgres)"]
        P[("funding_programs")]
    end

    P -- outbox --> W1["Embed → Milvus"]
    P -- outbox --> W2["Formalizer<br/>description → check_eligibility()"]
    P -- outbox --> W3["GLiNER tagging<br/>entities + themes"]
    W2 -.-> C
    W1 -.-> R

    S["Scraper agent<br/>funder URLs"] --> Q["Curator review<br/>(/admin)"] --> P
    F["Freshness worker<br/>source monitoring"] --> T["Change-triage agent"] --> RS["Rescraper agent<br/>updates description"] --> P
```

1. **Search**: User input → Extractor (text → `Project`) → `SearchPipeline` (retrieve → conformance check → rank) → enriched results
2. **Conformance**: `Project` + program codes → `RunnerPool` → `runtime_worker` (sandboxed Docker) → `EligibilityResult[]`
3. **Async enrichment**: Supabase outbox events → outbox workers → Milvus upserts / formalizer codegen / GLiNER tagging
4. **Ingestion**: funder URLs → scraper agent → `scraped_programs` (staging; code+tags generated at review time) → curator promotion → `funding_programs`. See [ingestion.md](ingestion.md).
5. **Freshness → triage → rescrape**: `freshness-worker` re-checks each program's sources → flags drift (`is_obsolete`) + enqueues `program_triage_outbox` → `outbox-triage` runs the change-triage agent (keep/adopt/ignore per hunk) → on a **kept** (meaningful) change it enqueues `program_rescrape_outbox` → `outbox-rescraper` runs the rescraper agent to update the description in place (revertible + audited). See [freshness-detection.md](freshness-detection.md), [change-triage-agent.md](change-triage-agent.md), [rescraper.md](rescraper.md).

## Components

### API layer (`src/api/`)

- `app.py` — FastAPI entry. CORS, health, custom OpenAPI/Swagger endpoints (to avoid 406 errors with strict Accept headers). Subpath deploy via `API_BASE_PATH`.
- `routers/matching.py` — `POST /matching/search`. Accepts free text or structured `Project`. Orchestrates extraction → retrieval → conformance → ranking, then enriches with program metadata + missing-field stats. Global singletons: `_embedder`, `_retriever`, `_pipeline` (one per process). `dataset` field selects Milvus collection.
- `routers/project.py` — `POST /project/extract`, `GET /project/schema`.
- `routers/attachments.py` — `POST /attachments/parse`. Parses `.txt/.md/.pdf/.docx`, returns text (no storage). Requires `python-multipart`, `pypdf`, `python-docx`. 10,000-char server-side cap per file.
- `routers/advisor.py` — `POST /advisor/sessions` and `POST /advisor/sessions/{session_id}/messages`. Both stream SSE (`text/event-stream`) framed events with `type` of `session`, `chunk`, `done`, or `error`. Backend issues `session_id` (uuid4) used as the LangGraph thread id.
- `routers/ingest.py` — ingestion + curation: `/ingest/jobs`, `/ingest/staging[/{id}][/generate]`, `/ingest/promote[-all]`, `/ingest/reject`, `/ingest/duplicates`, live-program `/ingest/programs[/{id}]` (browse/search/`sort`/edit/delete), and the freshness surface `/ingest/programs/{id}/sources/{ignore,resolve,apply}`. See [ingestion.md](ingestion.md), [curator-change-review.md](curator-change-review.md).
- `routers/programs.py` — `/programs/search` (@-mention autocomplete) + `/programs/{id}` detail.

### Search pipeline (`src/search/`)

- `pipeline.py` — `SearchPipeline` with sync `run()` / async `arun()`. Params: `retrieve_limit` (5000), `conformance_top_k` (5000), `ranking_strategy`.
- `retrieval.py` — `Retriever` holds `_stores: dict[str, ProgramVectorStore]`; `_get_store(dataset)` lazily creates `ProgramVectorStore(collection=f"programs_{dataset}")`. `retrieve()` / `aretrieve()` route to the correct collection. Hybrid dense + BM25 via Milvus.
- `conformance.py`:
  - `RunnerPool` — manages sandboxed runner containers (see Container Pool below).
  - `ConformanceEvaluator` — wraps `run_conformance_check()`.
  - `fetch_programs_from_supabase()` — chunked fetches (100/batch by id, 1000/page paginated).
  - `_resolve_supabase_url()` — prefers Kong endpoint when reachable, falls back to `host.docker.internal`.
- `rank.py` — ranker implementations.
- `programs_repo.py` — batch metadata fetcher (name, org, url, description, tags, themes).
- `missing_info.py` — post-pipeline missing-fields analysis.
- `schemas.py` — `SearchItem`, `SearchRequest` (with `dataset: str = "default"`), `SearchResponse`, `PipelineParams`, `RankingStrategy`.

### LangGraph assistants (`src/assistants/`)

- `extractor/` — text → `Project`. Graph: START → call_model → tools → respond → END. Tools: `get_nuts_details` (OpenCage geocoding), `ExtractorStructuredOutput`.
- `formalizer/` — generates `check_eligibility(project: Project) -> EligibilityResult`. Linear graph: START → formalize → END. Structured output for direct code generation.
- `advisor/` — stateful chat agent that helps users reason about whether a project fits a program. ReAct loop without tools (web-search or URL-fetch tools can be added). Compiled with in-process `MemorySaver` checkpointer keyed by session `thread_id`. Two scenarios — `clarify_fit` (does my project fit the mentioned programs?) and `project_chat` (open questions about the project and its results) — each with its own system prompt and seed template (`prompts.py`). Service layer (`service.py`) fetches program description via `programs_repo`, builds the seed message, and yields normalized stream events. The agent sees raw project text + program description only — no tags, themes, eligibility code, or `EligibilityResult`.
- `scraper/` — ingestion agent: funder seed URLs → `list[ScrapedProgram]` (German Markdown). ReAct loop (`call_model ⇄ tools → respond`) over ScrapeGraph (SGAI) `scrape_page` / `extract_page` tools, with throttle, context-budget and a hard fetch budget enforced in code; terminal `EmitPrograms` structured output. Reasoning model `google/gemini-3.1-flash-lite` via OpenRouter. Standalone (no DB); driven by the `scrape-worker`. See [ingestion.md](ingestion.md).

### Code runner (`code-runner/runtime_worker/`)

- `main.py` — sandboxed entrypoint. Parses stdin JSON `{project, programs: [{id, code}]}`, returns `EligibilityResult` dicts.
- Modes: `sequential` | `parallel_batch` | `auto` (switches at `auto_parallel_min` = 2000).
- `config.yaml`: `parallel_batch_size=1000`, `check_timeout_seconds=10`, `parallel_max_workers=null` (CPU count), `log_level=INFO`.
- Runs as `workeruser` (non-root). `_run_one()` and `_exec_code()` are pure Python — testable without Docker.

### Resident workers (event-driven, one container each)

- `outbox-vectorstore/` — polls `claim_funding_program_outbox` RPC, embeds programs, routes each event to `programs_{payload["dataset"]}`. Handles INSERT/UPDATE/DELETE.
- `outbox-codegen/` — polls `claim_program_codegen_outbox`, invokes the formalizer, updates `funding_programs.code`. Also processes staging rows at review time (`payload.target='scraped_program'`). `OUTBOX_FORMALIZATION_TIMEOUT` caps per-program work.
- `outbox-tagger/` — polls `claim_program_tagging_outbox`, runs GLiNER NER + theme classification, writes `funding_programs.tags`/`themes`. Model resident (~1.3 GiB). See [program-tagging.md](program-tagging.md).
- `freshness-worker` (`src/freshness/worker.py`) — time-driven sweep (not outbox): re-checks each program's sources, writes per-source status to `program_source_freshness` + the `is_obsolete` badge, records the triage trail, and enqueues `program_triage_outbox`. See [freshness-detection.md](freshness-detection.md).
- `outbox-triage` (`src/freshness/triage_worker.py`) — polls `claim_program_triage_outbox`, runs the change-triage agent per obsolete program; enqueues `program_rescrape_outbox` on a kept (meaningful) change. See [change-triage-agent.md](change-triage-agent.md).
- `outbox-rescraper` (`src/freshness/rescrape_worker.py`) — polls `claim_program_rescrape_outbox`, runs the rescraper agent to update a program's description in place (revertible + audited in `funding_program_revisions`). See [rescraper.md](rescraper.md).

The last two reuse the `robin-matcher` image with a command override (no separate Dockerfile).

### Ingestion (`src/ingestion/`)

The scraper front-end that fills `funding_programs` from funder URLs (full reference: [ingestion.md](ingestion.md)).

- `worker.py` — the `scrape-worker`: claims `scrape_jobs` (`claim_scrape_jobs` RPC), runs the scraper agent, writes results to `scraped_programs`. Low concurrency (`SCRAPE_WORKER_BATCH=1`); per-job SIGALRM timeout; error-backoff via the stale window. `python -m src.ingestion.worker` / `docker-compose.scrape-worker.yaml` (reuses the `robin-matcher` image).
- `repo.py` — jobs / staging / promotion data access (sync Supabase). `promote()` is the only writer to `funding_programs` in this flow; new-vs-update is the curator's `promotion_target`.
- Tables (`20260603000000`): `scrape_jobs` (queue) + `scraped_programs` (staging; an INSERT trigger from `20260629000000` enqueues review-time codegen+tagging) + `group_id`/`language`/`source_meta` on `funding_programs`.

### Models (`models/`)

- `project.py` — domain model: three optional project fields plus a nested `applicant` (four fields); see `docs/eligibility-schema.md`. Each field has `json_schema_extra.contextual_description` with keys `extractor` / `formalizer` / `user` for per-context prompting.
- `eligibility.py` — `EligibilityStatus` (ELIGIBLE | INELIGIBLE | NEEDS_REVIEW), `EligibilityResult` (violations, successes, missing_fields, unmodeled_requirements).
- `model_render/extracted_project.py` — extraction metadata wrapper (see below).

## Container Pool Pattern

API maintains a pool of pre-started code-runner containers.

- Label: `cc.runner.pool=1`. Name: `cc-runner-{timestamp}-{index}`.
- Pool size: `RUNNER_POOL_SIZE` (default 2). Rotation: `RUNNER_ROTATE_EVERY` (default 1).
- Acquire/release with `threading.Lock`, timeout default 5s.
- Containers started with `["sh", "-lc", "sleep infinity"]`. Code dispatch via `subprocess` calling `docker exec -i {name} python -u -m runtime_worker.main`.
- Security: `network_mode="none"`, read-only FS, `cap_drop=ALL`, `no-new-privileges`, 128MB memory, 0.5 CPU (500M nanocpus). `stdin_open=True` for exec.
- Self-recovery: `ensure_pool()` detects stopped containers and restarts them. Rotation happens in a background thread.
- Lazy init on first search request.

**Supabase URL resolution inside the API container**: detects Docker via `/.dockerenv` or `RUNNING_IN_DOCKER=1`, prefers Kong endpoint when reachable, otherwise rewrites `localhost` → `host.docker.internal`.

## Ranking Strategies

Three rankers (`src/search/rank.py`) selected via `ranking_strategy`. Distance from Milvus is interpreted as "higher is better."

| Strategy | Behavior |
|---|---|
| `BucketedRanker` (default) | Group by status (ELIGIBLE=0, NEEDS_REVIEW=1, None=2, INELIGIBLE=3), sort by distance within bucket. |
| `AdditiveRanker` | `composite = base_weight * base_score + bonus(status)`. Bonuses: ELIGIBLE +0.01, NEEDS_REVIEW 0, INELIGIBLE −0.02. |
| `MultiplicativeRanker` | `composite = base_score * factor(status)`. Factors: ELIGIBLE 1.5x, NEEDS_REVIEW 1.0x, INELIGIBLE 0.5x. |

## Extraction Metadata

Each extracted field is wrapped via `models/model_render/extracted_project.py`:

```python
{"value": 50000, "quote": "50000 EUR", "reasoning": "Text explicitly states funding amount as 50,000 EUR"}
```

Rules:
1. Quote required when value is present (unless field genuinely not mentioned).
2. Tool-derived values quote the **input** text (e.g., "Garching" for NUTS geocoding).
3. Inferred values quote the **basis** text (e.g., "registered NGO" → non-profit = true).
4. Boolean semantics: `null` = not mentioned, `true`/`false` = explicitly stated.
5. Validator emits warnings when quote missing or reasoning inconsistent.

This is what powers the UI's hover-highlight feature for verifying extractions.

## Multi-Dataset Routing

- `funding_programs.dataset TEXT NOT NULL DEFAULT 'default'` (migration `20260423000001_add_dataset_column.sql`).
- One collection per dataset. The bundled example seed and every default use `default` (`programs_default`); other datasets (e.g. a separately scraped corpus) get their own collection automatically.
- `Retriever._stores` keyed by dataset, lazy.
- `SearchRequest.dataset` threaded into `aretrieve()`.
- Outbox vectorstore reads `payload["dataset"]` from `funding_programs_emit_outbox()` trigger (INSERT/UPDATE/DELETE).
- `generate_seed.py`: `--dataset <name>`, auto-defaults `default` for JSON and xlsx and `scraped` for scraper JSONL. DELETE scoped `WHERE dataset = '...'`. INSERT includes `dataset` column, ends with `ON CONFLICT DO NOTHING`.
- The web UI serves one dataset, chosen at build time via `VITE_DATASET` (default `default`).

## Migration history (chronological)

- `20250828000000_add_funding_programs.sql` — initial schema + ID trigger
- `20250829001000_add_outbox_for_funding_programs.sql` — outbox table + triggers + claim RPC
- `20250905002000_add_program_codegen_outbox.sql` — codegen outbox
- `20260423000000_relax_url_uniqueness.sql` — drop URL unique index; ID trigger uses `url|name` composite
- `20260423000001_add_dataset_column.sql` — `dataset` column + outbox trigger update
- `20260526000000_add_program_tagging_outbox.sql` — tagging outbox + `tags`/`themes` columns
- `20260527000000_merge_requirements_into_description.sql` — merge `requirements` into `description`
- `20260603000000_add_scrape_ingestion.sql` — `scrape_jobs` + `scraped_programs` + `group_id`/`language`/`source_meta` on `funding_programs`
- `20260629000000_staging_generation.sql` — review-time code/tag generation (`code_status`/`tags_status`… on staging; `generating` job state + autogen trigger)
- `20260701000000_admin_tiers_and_timestamps.sql` — admin/role tiers + timestamps
- `20260701120000_codegen_tiers.sql` — scrape `tier` → codegen budget
- `20260701130000_freshness_detection.sql` — first freshness columns
- `20260702000000_freshness_history.sql` — anchor + rolling `content_history` + `classify`
- `20260706000000_per_source_freshness.sql` — `program_source_freshness` (per-Referenz tracking)
- `20260707000000_unify_program_sources.sql` — unify the source list
- `20260708000000_change_triage.sql` — `triage_sig` / `triage_dismissed`
- `20260709000000_change_triage_notes.sql` — `triage_keep_notes`
- `20260716000000_change_triage_snapshots.sql` — `content_snapshots` (recurrence trail) + `adopted_log`
- `20260717000000_change_triage_titles.sql` — `triage_keep_titles`
- `20260718000000_pdf_text.sql` — `pdf_byte_sha` / `pdf_reissued_at` (PDF text-vs-bytes freshness)
- `20260720000000_triage_outbox.sql` — `program_triage_outbox` + enqueue/claim RPCs (event-driven triage)
- `20260721000000_source_unreachable_since.sql` — per-source „offline seit"
- `20260727000000_rescraper.sql` — `funding_program_revisions` (description history + revert) + `program_rescrape_outbox` + enqueue/claim RPCs (event-driven rescrape)
- `20260730000000_rescrape_traceability.sql` — revision `title` + per-source `rescrape_log` („Bearbeitete Änderungen")
- `20260731000000_rescrape_references.sql` — source `deleted_at` (soft-delete) + revision `sources_snapshot`/`source_changes`/`reviewed_at` + `funding_programs.rescrape_checked_at` (rescraper reference authority + revertibility)
- `20260801000000_major_change_gate.sql` — `program_source_freshness.major_change_at` (major-change human gate → „Handlungsbedarf" queue; see [design-decisions.md](design-decisions.md) R11)
