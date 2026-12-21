# HTTP API

The API is a FastAPI app (`src/api/`). The authoritative, always-current reference is the
interactive Swagger UI at **`http://localhost:8030/docs`** (OpenAPI JSON at `/openapi.json`).
This page gives the overview and a few worked examples.

## Endpoints

| Group | Method & path | Purpose |
|---|---|---|
| Ops | `GET /health` | Health check |
| Matching | `POST /matching/search` | Main entry: free text and/or a structured `Project` → ranked programs with eligibility results |
| Project | `POST /project/extract` | Free text → structured `Project` (with per-field quote + reasoning) |
| | `GET /project/schema` | JSON Schema of `Project` (drives the step-2 form) |
| | `GET /project/field-descriptions` | Human-readable field descriptions |
| Programs | `GET /programs/{program_id}` | Full program details |
| | `POST /programs/batch` | Details for several programs |
| Attachments | `POST /attachments/parse` | Extract text from an uploaded PDF / DOCX / text file |
| Advisor | `POST /advisor/sessions` | Start a "Clarify with AI" chat session (SSE stream) |
| | `POST /advisor/sessions/{session_id}/messages` | Follow-up message (SSE stream) |
| | `POST /advisor/sessions/{session_id}/regenerate` | Regenerate the last answer (SSE stream) |
| Ingestion | `/ingest/*` | Scrape jobs, staging review, promotion, freshness review and revisions — used by the `/admin` UI; see [ingestion.md](ingestion.md) and [curator-change-review.md](curator-change-review.md) |

Advisor SSE events have the form `data: {"type": "session|chunk|done|error", ...}\n\n`.

## `POST /matching/search`

```json
{
  "text": "free-text project description (optional if project is given)",
  "project": { "...": "structured Project (optional; skips extraction)" },
  "attachments": [ { "...": "parsed attachments (optional)" } ],
  "dataset": "default",
  "retrieve_limit": 5000,
  "conformance_top_k": 5000,
  "ranking_strategy": "bucketed"
}
```

- At least one of `text`, `attachments` or `project` is required. Text and attachments are combined
  into one context that feeds both the extractor (when `project` is absent) and the retrieval query.
- `dataset` selects the program set (`funding_programs.dataset` → Milvus collection `programs_{dataset}`).
- `conformance_top_k` must be ≤ `retrieve_limit`.
- `ranking_strategy`: `bucketed` (default — group by eligibility status, then score within buckets),
  `additive` (retrieval score + eligibility bonuses) or `multiplicative`.

Each result item carries the program data, the retrieval distance, a composite score and an
`eligibility_result`:

```json
{
  "status": "eligible | ineligible | needs_review",
  "violations": [],
  "successes": ["..."],
  "missing_fields": ["applicant"],
  "unmodeled_requirements": ["..."]
}
```

`metadata.missing_fields_counts` aggregates which `Project` fields would resolve the most
`needs_review` results — the UI uses it to ask the user for exactly those fields.

## The `Project` model

`models/project.py` models only **hard eligibility knockouts** (offer terms such as amount or
duration are deliberately not part of it — see [eligibility-schema.md](eligibility-schema.md)):

| Field | Meaning |
|---|---|
| `project_location_nuts` | Project location as an EU NUTS code (hierarchical, e.g. `DE254`) |
| `project_has_started` | Whether the project has already started |
| `project_is_noncommercial` | Whether the project is non-commercial |
| `applicant.kind` | `individual`, `organization` or `informal_initiative` |
| `applicant.age` | Age (individuals) |
| `applicant.legal_form` | Legal form (organizations) |
| `applicant.is_gemeinnuetzig` | Recognized as non-profit (gemeinnützig) |

Booleans use `null` for "not mentioned". Extraction wraps every field as `{value, quote, reasoning}`
where `quote` is verbatim from the input — that is what powers the UI's hover highlighting.

## Examples

```bash
# Extract a Project from free text
curl -X POST http://localhost:8030/project/extract \
  -H "Content-Type: application/json" \
  -d '{"text": "Wir sind ein gemeinnütziger Verein in Nürnberg und planen ein Gemeinschaftsgarten-Projekt, das im Frühjahr startet."}'

# Search with free text
curl -X POST http://localhost:8030/matching/search \
  -H "Content-Type: application/json" \
  -d '{"text": "Gemeinnütziger Verein in Bayern sucht Förderung für ein Naturschutzprojekt", "retrieve_limit": 100}'

# Search with a structured Project
curl -X POST http://localhost:8030/matching/search \
  -H "Content-Type: application/json" \
  -d '{"text": "Naturschutz", "project": {"project_location_nuts": "DE254", "project_has_started": false,
       "applicant": {"kind": "organization", "is_gemeinnuetzig": true}}}'
```

The programs, prompts and UI are German, so German input gives the best results.

## Sub-path deployments

Set `API_BASE_PATH` (e.g. `/robin`) to serve the API under a prefix; the custom OpenAPI handler adds
a matching `servers` block so Swagger's "Try it out" keeps working.
