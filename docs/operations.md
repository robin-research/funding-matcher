# Operations

Running ROBIN locally: Docker, Supabase, Milvus, the workers, maintenance commands, troubleshooting.

All commands run from the repository root. Secrets come from `.env` (copy `.env.example`); the
dev scripts and `docker compose` read it automatically. For one-off Python commands use
`uv run --env-file .env ...`.

## Endpoints (host ports)

| Service | Port | Notes |
|---|---|---|
| Web UI | 3030 | Internal container port stays 3000 |
| API | 8030 | Container runs on 8000, `/docs` for Swagger |
| Supabase | 54321 | Local CLI default; Studio on 54323 |
| Milvus | 19531 | Health on 9092 |
| Attu (Milvus GUI) | 8001 | |
| MinIO Console | 9011 | MinIO API on 9010 (`minioadmin` / `minioadmin`) |

## Quick Start

```powershell
./scripts/dev_up.ps1
./scripts/dev_down.ps1
```
```bash
./scripts/dev_up.sh
./scripts/dev_down.sh
```

PowerShell execution blocked: `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`.

`dev_up` starts Supabase (and resets it: migrations + the example seed), Milvus + Attu, the
`outbox-vectorstore` / `outbox-codegen` / `outbox-tagger` workers, the API, the `scrape-worker`,
the `freshness-worker` and the web UI. The two LLM-backed freshness follow-up workers are opt-in
(see [Freshness & change-triage](#freshness--change-triage)).

## Manual Docker Operations

```bash
# Build images
docker build -f Dockerfile -t robin-matcher .
docker build -f code-runner/Dockerfile -t robin-matcher-code-runner .

# Stacks
docker compose -f docker-compose.milvus.yaml up -d
docker compose -f docker-compose.outbox-vectorstore.yaml up -d --build
docker compose -f docker-compose.outbox-codegen.yaml up -d --build
docker compose -f docker-compose.outbox-tagger.yaml up -d --build
```

Run the API server (Windows uses double slashes for the Docker socket):

```bash
docker run --rm -p 8030:8000 --env-file .env \
  --network=robin-milvus --add-host=host.docker.internal:host-gateway \
  -e MILVUS_URI=http://robin-milvus-standalone:19530 \
  -v /var/run/docker.sock:/var/run/docker.sock robin-matcher
```

## Supabase

```bash
uv run -- supabase start
uv run -- supabase status   # prints the service-role key for .env
uv run -- supabase stop
```

**Reset and reseed.** `supabase db reset` wipes the schema, re-applies every migration in
`supabase/migrations/` and loads `supabase/seed.sql` — by default the 10 bundled, fictional example programs
(dataset `default`). The INSERT triggers enqueue every program, so the running workers embed,
tag and generate eligibility code for them automatically.

```bash
uv run -- supabase db reset
docker restart outbox-vectorstore outbox-tagger   # optional: pick up the new rows immediately
```

**Load your own programs.** `db_seed/generate_seed.py` turns a JSON array (same shape as
`db_seed/example_programs.json`), an Excel sheet (one program per row), or a scraper JSONL into a
dataset-scoped `supabase/seed.sql`, then apply it to the running database:

```bash
uv run python db_seed/generate_seed.py --from-json my_programs.json --dataset default
docker exec -i supabase_db_robin-funding-matcher psql -v ON_ERROR_STOP=1 -U postgres -d postgres < supabase/seed.sql
```

The seed only deletes rows of its own dataset, so datasets can be loaded independently. See
[`db_seed/README.md`](../db_seed/README.md).

**Migrations only** (keeps data; every migration is written to be re-runnable):

```bash
for f in supabase/migrations/*.sql; do
  docker exec -i supabase_db_robin-funding-matcher \
    psql -v ON_ERROR_STOP=1 --single-transaction -U postgres -d postgres < "$f"
done
```

## Milvus

```bash
# Health
curl http://localhost:9092/healthz

# Reset a collection (the vectorstore worker recreates it on the next event)
MILVUS_URI=http://localhost:19531 MILVUS_COLLECTION=programs_default \
  uv run python scripts/reset_vectorstore.py

# Logs
docker logs robin-milvus-standalone
```

Isolated containers: `robin-milvus-standalone`, `robin-milvus-etcd`,
`robin-milvus-minio`. Internal network: `robin-milvus`. The API connects via
`http://robin-milvus-standalone:19530`. Attu (`http://localhost:8001`) and the Milvus web UI
(`http://localhost:9092/webui/`) are handy for inspecting collections and vectors.

## Outbox Workers

```bash
docker logs -f outbox-vectorstore
docker logs -f outbox-codegen
docker logs -f outbox-tagger

docker compose -f docker-compose.outbox-vectorstore.yaml restart
docker compose -f docker-compose.outbox-codegen.yaml restart
docker compose -f docker-compose.outbox-tagger.yaml restart
```

Workers auto-reconnect with exponential backoff. `OUTBOX_FORMALIZATION_TIMEOUT` (60 s in code, 600 s in `docker-compose.outbox-codegen.yaml`; range 0–600 s) caps formalization per program; exceeding it marks the program as error and retries per outbox policy. The `outbox-tagger` worker keeps a GLiNER model resident (~1.3 GiB) and processes one program at a time on CPU (~3-10 s each). See [program-tagging.md](program-tagging.md) for the data model, taxonomy edit cycle, and the `scripts/reenqueue_stale_tags.py` workflow.

Three more resident workers reuse the `robin-matcher` image (command override, no separate build) and are covered in **Freshness & change-triage** below: `freshness-worker`, `outbox-triage`, and `outbox-rescraper`.

## Freshness & change-triage

Resident workers keep monitored sources fresh and auto-triage what drifts. Concepts:
[freshness-detection.md](freshness-detection.md), [change-triage-agent.md](change-triage-agent.md),
[rescraper.md](rescraper.md), [curator-change-review.md](curator-change-review.md); the *why* in
[design-decisions.md](design-decisions.md).

```bash
docker compose -f docker-compose.freshness-worker.yaml up -d   # started by dev_up; reuses image, no --build
docker compose -f docker-compose.outbox-triage.yaml up -d      # opt-in (LLM calls)
docker compose -f docker-compose.outbox-rescraper.yaml up -d   # opt-in (LLM + ScrapeGraph calls)

docker logs -f freshness-worker    # per-source change detection → funding_programs.is_obsolete
docker logs -f outbox-triage       # event-driven change-triage agent (drains program_triage_outbox)
docker logs -f outbox-rescraper    # rescraper agent — updates the description (drains program_rescrape_outbox)
```

- **`freshness-worker`** (`src/freshness/worker.py`) sweeps every program of `FRESHNESS_DATASET` (default `default`) on an interval (`FRESHNESS_CHECK_INTERVAL_S`, 24 h), fetches (plain HTTP → curl_cffi anti-bot → content-island → SGAI for JS pages), and writes per-source status to `program_source_freshness` + the program `is_obsolete` badge. It also records `content_snapshots` (the triage trail), stamps `unreachable_since`, and **enqueues** obsolete programs into `program_triage_outbox`.
- **`outbox-triage`** (`src/freshness/triage_worker.py`) drains that queue and runs the change-triage agent per program (keep/adopt/ignore). When it **keeps** a change as meaningful it enqueues `program_rescrape_outbox`.
- **`outbox-rescraper`** (`src/freshness/rescrape_worker.py`) drains that queue and runs the **rescraper agent** — updates the program's description in place (or accepts/defers), revertible + audited in `funding_program_revisions`. Manual: `uv run python -m src.assistants.rescraper.run <program_id> [--dry-run]`.

### Maintenance commands

Run them with `uv run --env-file .env python -m ...` on the host, or inside the worker image with
`docker compose -f docker-compose.freshness-worker.yaml run --rm freshness-worker python -m ...`.

| Command | Purpose |
|---|---|
| `src.freshness.baseline --reset-only` | Re-anchor every source of the dataset (DB-only reset; the worker re-fetches on its next sweeps). Use after a reset or to clear stale state. |
| `src.assistants.change_triage.run --dataset default` | **Backfill** — run the triage agent over the current obsolete backlog (programs that went obsolete before the triage worker was running). Add `--force` to ignore `triage_sig` and re-judge everything after a prompt/model change. |
| `src.freshness.clear_rules --dataset default [--dry-run]` | Reset tool — delete all ignore rules + agent triage state (keeps `content_snapshots` **and the Änderungsverlauf**); resurfaces every suppressed diff. `--clear-revisions` also wipes the revision history. |
| `scripts.ensure_revision_baselines --dataset default --dry-run` | Verify / repair the baseline-revision invariant (below). |

**Do not** reset the baseline before a backfill you care about — it discards the pending diffs the agent would judge.

### Invariant: every program has a baseline revision

`list_revisions` diffs each revision against the **previous stored one**, so a program whose
`funding_program_revisions` history is empty renders its first change as plain text — no green/red
diff, no „Beschreibung zurücksetzen". Every path that creates a program, or empties its history,
must leave an `origin='baseline'` row behind: `promote()` writes one, the generated `seed.sql`
writes one per seeded program, and `clear_suppression_rules(clear_revisions=True)` re-bases each
program on its current description. Verify or repair at any time:

```bash
uv run --env-file .env python -m scripts.ensure_revision_baselines --dataset default --dry-run
```

A non-zero „would write" count means something bypassed the invariant — find it rather than just
running the repair, because the pre-change text of those programs is already lost.

### Hidden programs

`funding_programs.hidden` excludes a program from **every** search path while keeping it in the
database, in the admin list, and in the freshness → triage → rescraper chain. It exists because a
record can be worth keeping without being fit to serve: the scraper found content but could not
attribute it safely (`needs_human`), or gave up. Discarding those loses the sources, the process
log and the monitoring history; serving them pollutes search. Keeping them monitored is the point —
a dead link coming back is exactly the signal that lets a curator un-hide the program.

- **Set automatically** at promote/seed time for `needs_human` and `gave-up:*`. One-way: a later
  successful scrape never un-hides a program a curator hid deliberately.
- **Cleared only by a curator** (admin panel → expand a program → the eye button, applied
  immediately). The agents never set it; the rescraper escalates via `needs_human` instead.
- **Enforced in Postgres**, in `programs_repo`'s three read paths — so a hidden program cannot be
  served even while Milvus still holds its vector (the outbox worker removes it asynchronously).
- Filter the admin list with the **„Ausgeblendet"** chip; hidden rows carry an eye-off icon.

## Funding-program ingestion (scraper)

Full reference (data model, components, endpoints, reliability): [ingestion.md](ingestion.md).
Operational essentials below.

The scraper front-end fills `funding_programs` from funder URLs. Flow:

```
scrape_jobs (you enqueue URL-sets)
  → scrape-worker runs the LangGraph agent (src/assistants/scraper)
  → scraped_programs (staging; nothing downstream fires)
  → curator approves + sets promotion_target (null = new | existing id = update)
  → POST /ingest/promote → insert/update funding_programs
  → the outbox triggers above auto re-embed / re-tag / re-codegen
```

The worker (`docker-compose.scrape-worker.yaml`) reuses the `robin-matcher`
image and runs `python -m src.ingestion.worker`. It needs `SGAI_API_KEY` (ScrapeGraph)
and `OPENROUTER_API_KEY` (the agent's `gemini-3.1-flash-lite` reasoning model) in addition
to the Supabase creds. Low concurrency by design (`SCRAPE_WORKER_BATCH=1`); the ScrapeGraph
rate limit is the constraint.

```bash
docker logs -f scrape-worker
docker compose -f docker-compose.scrape-worker.yaml up -d   # reuses robin-matcher image; no --build
```

**Admin UI:** the web UI has an unlisted `/admin` page to enqueue jobs and review → promote/reject
staged programs visually — no curl needed. It calls the endpoints below.

```bash
# enqueue one program (its seed URLs) for the worker
curl -X POST localhost:8030/ingest/jobs -H "Content-Type: application/json" \
  -d '{"provided_urls":[{"role":"Programm","url":"https://www.example.de/foerderung/"}],"dataset":"default"}'

# review the staging queue, then promote (null target = new program; a uuid = update it)
curl "localhost:8030/ingest/staging?review_status=pending"
curl -X POST localhost:8030/ingest/promote -H "Content-Type: application/json" \
  -d '{"staging_id":"<id>","promotion_target":null,"reviewer":"me"}'
curl -X POST localhost:8030/ingest/reject  -H "Content-Type: application/json" \
  -d '{"staging_id":"<id>","reason":"low quality"}'
```

Promotion is the only writer to `funding_programs` in this flow; identity is the curator's
deliberate choice (`promotion_target`), not an automatic key.

## Container Pool

```bash
# List
docker ps -a --filter "label=cc.runner.pool=1"

# View API logs
docker logs -f robin-matcher-api

# Clean up orphans
docker rm -f $(docker ps -aq --filter "label=cc.runner.pool=1")
```

The pool initializes lazily on first search request. Crashed containers are restarted by `ensure_pool()`. With default `RUNNER_ROTATE_EVERY=1`, expect background container churn after every execution.

## API Smoke Tests

```bash
curl http://localhost:8030/health
curl http://localhost:8030/project/schema

curl -X POST http://localhost:8030/project/extract \
  -H "Content-Type: application/json" \
  -d '{"text": "Wir sind ein gemeinnütziger Verein in Nürnberg und planen ein Gemeinschaftsgarten-Projekt."}'

curl -X POST http://localhost:8030/matching/search \
  -H "Content-Type: application/json" \
  -d '{"text": "Gemeinnütziger Verein in Bayern sucht Förderung für ein Naturschutzprojekt", "retrieve_limit": 100}'
```

Full endpoint reference: [api.md](api.md).

## API Subpath Deployments

Set `API_BASE_PATH` (e.g., `/robin`, no trailing slash). The custom OpenAPI handler adds a `servers` block so Swagger UI "Try it out" works correctly.

## LangSmith Tracing

```bash
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=...
LANGSMITH_PROJECT=robin
```

Tracing works when graphs are invoked directly (not only via LangGraph API). Use `LANGSMITH_PROJECT` to group runs.

## Troubleshooting

**"All runner containers are busy"** — raise `RUNNER_POOL_SIZE` or check for stuck containers (`docker ps -a --filter "label=cc.runner.pool=1"`), remove them, and restart the API to recreate the pool.

**Supabase connection errors** — verify `SUPABASE_URL`; ensure `supabase status` shows running. Inside Docker, the system rewrites `localhost` → `host.docker.internal` and prefers `http://kong:8000` when reachable.

**Missing program code** (conformance checks return "Empty code") — check `docker logs outbox-codegen`; the codegen worker fills `funding_programs.code` from outbox events.

**Missing program tags / themes / highlights** — check `docker logs outbox-tagger`; if the model load is still in progress the first batch is delayed by a few seconds. Verify the outbox queue is draining with `psql -c "select count(*) from program_tagging_outbox where processed_at is null;"`. On schema bumps, run `scripts/reenqueue_stale_tags.py` to re-tag stale rows.

**Search returns nothing** — the vectorstore worker may still be embedding (`docker logs outbox-vectorstore`), or the UI was built for a different `VITE_DATASET` than the data you loaded.

**OpenAPI 406 errors** — use `/docs` (custom endpoint handles strict Accept headers). Third-party OpenAPI clients with `Accept: application/json` only may fail against default FastAPI.

**Container won't start** — verify Docker daemon and socket permissions (`ls -la /var/run/docker.sock`); on Windows ensure Docker Desktop is running and mount the socket as `//var/run/docker.sock`.

**Import errors in code runner** — `PYTHONPATH` must include `/app` and `/app/src`; rebuild the runner image.

**Port 3030 / 8030 / 5173 in use**:
```bash
# Windows
netstat -ano | findstr :3030
# macOS/Linux
lsof -i :3030
```

**API connection from UI**: check `VITE_API_BASE_URL` in `web-ui/.env`, verify `curl http://localhost:8030/health`, look at browser console for CORS.

**UI build fails**:
```bash
cd web-ui
rm -rf node_modules node_modules/.vite
npm ci
```

## Performance Notes

- Auto-parallel switches sequential → `parallel_batch` at 2000 programs. Below that, sequential is faster (process spawn overhead).
- Each parallel batch (1000 programs) runs in a separate process with an independent 10s timeout.
- For small result sets, leave default; do not force parallel.
- Slow searches: raise `RUNNER_POOL_SIZE` for concurrent requests, or lower `conformance_top_k`.

## Docker Images

| Image | Base | Purpose |
|---|---|---|
| `robin-matcher` | `ghcr.io/astral-sh/uv:python3.13-bookworm-slim` | API server. Includes Docker CLI for spawning workers. Entry: `uvicorn src.api.app:app --host 0.0.0.0 --port 8000`. |
| `robin-matcher-code-runner` | same | Sandboxed runner. Non-root `workeruser`. `PYTHONPATH=/app:/app/src`. Entry: `python -m runtime_worker.main`. |

Dockerfiles are written to work without BuildKit (legacy builder compatible). `.dockerignore` excludes `volumes/` to keep build context small.
