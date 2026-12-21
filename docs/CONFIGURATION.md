# Configuration Guide

This document describes the centralized configuration system for the ROBIN Funding Matcher.

## Overview

All configuration is managed through a **centralized Pydantic Settings class** that provides:

- ✅ **Type safety** - Configuration values are validated at startup
- ✅ **Clear defaults** - Sensible defaults for all optional settings
- ✅ **Single source of truth** - No scattered `os.environ.get()` calls
- ✅ **Documentation** - Every setting has a description
- ✅ **Validation** - Invalid values are rejected with clear error messages
- ✅ **Environment variable support** - Automatically reads from env vars
- ✅ **.env file support** - Reads from `.env` file in project root

## Quick Start

### Using in Python Code

```python
from src.config import get_settings

# Get settings instance
settings = get_settings()

# Access configuration
print(settings.supabase_url)
print(settings.runner_pool_size)
print(settings.log_level)
```

### Setting Values

Configuration can be set via:

1. **Environment variables** (highest priority)
2. **.env file** in project root
3. **Default values** (lowest priority)

Example `.env` file:

```bash
# Supabase
SUPABASE_URL=http://localhost:54321
SUPABASE_SERVICE_ROLE_KEY=your-service-role-key

# Runner Pool
RUNNER_POOL_SIZE=4
RUNNER_ROTATE_EVERY=10

# Outbox Workers
OUTBOX_BATCH_SIZE=20
OUTBOX_MAX_CONCURRENT=15

# Logging
LOG_LEVEL=INFO
LOG_FORMAT_JSON=false

# LLM APIs
OPENAI_API_KEY=your-openai-api-key
COHERE_API_KEY=your-cohere-api-key
```

## Configuration Reference

### Supabase Configuration

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `supabase_url` | str | `http://127.0.0.1:54321` | Supabase instance URL |
| `supabase_service_role_key` | str | **Required** | Service role key for admin operations |
| `supabase_wait_timeout` | float | `60.0` | Timeout waiting for Supabase to be ready (1-300s) |
| `supabase_fetch_chunk_size` | int | `100` | Chunk size for fetching programs (1-1000) |
| `supabase_fetch_max_concurrent` | int | `5` | Max concurrent fetch operations (1-20) |
| `supabase_fetch_retry_attempts` | int | `3` | Retry attempts for failed fetches (1-10) |

### Milvus Configuration

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `milvus_uri` | str | `http://localhost:19530` | Milvus connection URI |
| `milvus_token` | str | `root:Milvus` | Authentication token (user:password) |

### Container Runner Pool

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `runner_pool_id` | str | `default` | Pool label (lets codegen + API keep separate pools). |
| `runner_pool_size` | int | `2` | Pre-started (warm) containers (1-20). |
| `runner_pool_max_size` | int | `5` | Autoscaling ceiling — the pool grows past `runner_pool_size` under load up to here. |
| `runner_pool_idle_timeout` | float | `300.0` | Idle seconds before an above-baseline container is reaped. |
| `runner_rotate_every` | int | `1` | Executions before rotating a container (0=never) — sandbox-state hygiene. |
| `runner_exec_timeout` | float | `30.0` | Execution timeout in seconds (>0, ≤300). |
| `worker_image_name` | str | `robin-matcher-code-runner` | Docker image name. |

### API Server

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `api_host` | str | `0.0.0.0` | Host address for API server |
| `api_port` | int | `8000` | Port for API server (1-65535) |
| `api_base_path` | str | `""` | Base path for subpath deployment (e.g., `/api`) |

**Note:** `api_base_path` is automatically validated to start with `/` and not end with `/`.

### Outbox Workers

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `outbox_poll_interval` | float | `2.0` | Polling interval in seconds (>0, ≤60) |
| `outbox_batch_size` | int | `10` | Events claimed per batch (1-100) |
| `outbox_max_concurrent` | int | `10` | Max concurrent operations (1-50) |
| `outbox_app_import` | str | `src.vectorstore` | Base module path for vectorstore worker imports |
| `outbox_embedder` | str | `src.vectorstore.embeddings.Embedder` | Full import path for embedder class |
| `outbox_store` | str | `src.vectorstore.program_store.ProgramVectorStore` | Full import path for vector store class |
| `outbox_formalization_timeout` | float | `60.0` (`docker-compose.outbox-codegen.yaml` sets `600.0`) | Per-program codegen wall-clock cap (0–600 s); exceeding → error + retry. |

### LangSmith Tracing

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `langsmith_tracing` | bool | `False` | Enable LangSmith tracing |
| `langsmith_project` | str | `robin-funding-matcher` | Project name for traces |
| `langsmith_api_key` | str? | `None` | API key (required if tracing enabled) |

**Validation:** If `langsmith_tracing=True`, `langsmith_api_key` must be provided.

### LLM API Keys

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `openai_api_key` | str? | `None` | OpenAI API key for GPT models |
| `cohere_api_key` | str? | `None` | Cohere API key for embeddings |
| `opencage_api_key` | str? | `None` | OpenCage API key for geolocation |

> The LangGraph assistants read `OPENROUTER_API_KEY` (preferred) / `OPENAI_API_KEY`
> directly from the environment when constructing their chat model — they are not part
> of the centralized `Settings`. Per-assistant model choice lives in each
> `config.yaml` (e.g. the scraper uses `google/gemini-3.1-flash-lite`).

### Scraper / Ingestion

Read **directly from the environment** by the scraper agent / `scrape-worker` (not via the
central `Settings`). The agent also needs `OPENROUTER_API_KEY` (reasoning LLM) and the
worker needs the usual `SUPABASE_*` credentials. Full reference: [ingestion.md](ingestion.md).

| Variable | Default | Description |
|----------|---------|-------------|
| `SGAI_API_KEY` | **Required** (worker) | ScrapeGraph API key — the scrape/extract fetch backend. |
| `SCRAPE_WORKER_BATCH` | `1` | Jobs claimed per poll (keep low for the rate limit). |
| `SCRAPE_JOB_TIMEOUT_S` | `240` | Hard per-job wall-clock cap (SIGALRM, Unix). |
| `SCRAPE_CLAIM_STALE_S` | `600` | Re-claim window for stuck/errored jobs (also the retry backoff). |
| `SCRAPER_REQUEST_GAP_S` | `6` | Min gap between ScrapeGraph requests. |
| `SCRAPER_RATELIMIT_WAIT_S` | `60` | Wait after a ScrapeGraph rate-limit hit. |
| `SCRAPER_MAX_RETRIES` | `2` | ScrapeGraph fetch retries. |
| `SCRAPER_SMALL_BYTES` / `SCRAPER_LARGE_BYTES` | `8 KiB` / `40 KiB` | Context-budget thresholds (ingest whole / skip raw → extract). |

The per-program fetch budget and the reasoning model live in
`src/assistants/scraper/config.yaml` (`scraper.scrape_budget`, default 20; `scraper_model`).

### Freshness & Change-triage

Read **directly from the environment** by `freshness-worker` (`src/freshness/worker.py`,
`pdf_text.py`, `sgai.py`) and `outbox-triage` (`triage_worker.py`) — not via central `Settings`.
Defaults live in code + the compose files. The change-triage agent additionally needs
`OPENROUTER_API_KEY`; JS-page rendering needs `SGAI_API_KEY`. Concepts:
[freshness-detection.md](freshness-detection.md); rationale: [design-decisions.md](design-decisions.md).

| Variable | Default | Description |
|----------|---------|-------------|
| `FRESHNESS_DATASET` | `default` | Dataset the sweep monitors. |
| `FRESHNESS_CHECK_INTERVAL_S` | `86400` | Re-check cadence per program (24 h, in code and in `docker-compose.freshness-worker.yaml`). Raising it cuts fetch volume and SGAI spend proportionally. |
| `FRESHNESS_POLL_S` | `30` | How often the loop looks for due programs. |
| `FRESHNESS_BATCH` | `20` | Programs per sweep batch. |
| `FRESHNESS_CONCURRENCY` | `8` | Bounded thread pool (distinct hosts in parallel; per-host gap still applies). |
| `FRESHNESS_REQUEST_GAP_S` | `1.0` | Min gap between requests to the **same** host. |
| `FRESHNESS_HISTORY_N` | `30` | Rolling-log length (checks kept per source). |
| `FRESHNESS_SNAPSHOT_N` | `5` | Changed-content snapshots kept per source (the triage recurrence trail). |
| `FRESHNESS_JS_THIN_BYTES` | `800` | Below this normalized-text size a page is "JS-thin" → island/SGAI escalation. |
| `FRESHNESS_IMPERSONATE_ENABLED` / `FRESHNESS_IMPERSONATE` | `1` / `chrome` | curl_cffi browser-fingerprint retry past passive anti-bot. |
| `FRESHNESS_ISLAND_ENABLED` / `FRESHNESS_ISLAND_MIN_BYTES` | `1` / — | Embedded content-island recovery (`__NEXT_DATA__` etc.). |
| `FRESHNESS_SGAI_ENABLED` | `1` | SGAI render escalation for JS-only (`unverifiable`) sources. |
| `FRESHNESS_SGAI_INTERVAL_S` | `0` | Re-render cadence for JS pages (0 = every sweep; raise to save SGAI credits). |
| `FRESHNESS_SGAI_CONCURRENCY` | `1` | Cap on concurrent SGAI renders (account rate limit) — independent of the fetch pool. |
| `FRESHNESS_SGAI_MAX_FAILURES` | `3` | SGAI give-up threshold → `manual`. |
| `FRESHNESS_MANUAL_RETRY_S` | `2592000` | Retry a `manual` source on this slow cadence (30 d) so it's never a permanent blind spot. |
| `FRESHNESS_PDF_MAX_BYTES` | `20 MiB` | Skip text extraction above this (byte-hash instead). |
| `FRESHNESS_PDF_MIN_CHARS` / `_PER_PAGE` | `200` / `30` | Below this a PDF's extracted text is treated as unreadable (`pdf_bytes`). |
| `FRESHNESS_TRIAGE_ENQUEUE` | `1` | Enqueue obsolete programs for the `outbox-triage` worker. Off → run `uv run python -m src.assistants.change_triage.run` manually. |
| `TRIAGE_POLL_S` / `TRIAGE_BATCH_SIZE` | `10` / `5` | `outbox-triage` poll cadence / programs judged per claim. |
| `RESCRAPE_POLL_S` / `RESCRAPE_BATCH_SIZE` | `15` / `3` | `outbox-rescraper` poll cadence / programs rescraped per claim (each runs an LLM edit — kept small). |
| `FRESHNESS_SETTLE_K` | `3` | Consecutive checks a state must persist before it flips the badge — used for BOTH content drift (`obsolete`) and reachability (`unreachable`/Offline). A source that was reachable rides out < K transient misses; one that was never reachable is Offline on its first miss. K × the check cadence: ≈ 3 days at the default 24 h cadence, ≈ 18 h at 6 h. |
| `FRESHNESS_MAJOR_DELETION_RATIO` / `FRESHNESS_MAJOR_MIN_LINES` | `0.8` / `10` | A content change is **major** (→ human gate „Handlungsbedarf", not auto-triaged) when at least this fraction of the anchor's lines were **deleted** (`removed / old ≥ ratio`) AND at least this many lines were removed. Keyed on deletion so a large *addition* never gates; deliberately high (redesign/hijack only). |
| `FRESHNESS_RESCRAPE_OFFLINE` / `RESCRAPE_OFFLINE_COOLDOWN_DAYS` | `1` / `7` | Enqueue an offline-repair rescrape for a program with a settled-Offline source (the agent may repair OR remove it — only the never-orphan floor still guards removal) / retry it at most once per this many days. |
| `RESCRAPER_MODEL` / `RESCRAPER_TIERS` / `RESCRAPER` | (config.yaml) | Rescraper model + budget tiers (sparsam/standard/gruendlich, default standard) + settings. Mirror the scraper's; override via env if needed. |

### Logging

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `log_level` | str | `INFO` | Global logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL) |
| `log_format_json` | bool | `False` | Use JSON format for logs (recommended for production) |

### Runtime Worker (Code Runner Container)

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `runtime_mode` | str | `auto` | Execution mode (sequential, parallel_batch, auto) |
| `runtime_auto_parallel_min` | int | `2000` | Min programs to switch to parallel in auto mode (≥1) |
| `runtime_check_timeout` | float | `10.0` | Timeout per batch in seconds (>0, ≤300) |
| `runtime_parallel_batch_size` | int | `1000` | Programs per batch in parallel mode (≥1) |
| `runtime_parallel_max_workers` | int? | `None` | Max worker processes (None = CPU count, ≥1) |

## Validation

Settings are validated at startup. Invalid values will raise a `ValidationError`:

```python
# Example: Invalid pool size
RUNNER_POOL_SIZE=0  # Error: ensure this value is greater than or equal to 1

# Example: Missing required field
# SUPABASE_SERVICE_ROLE_KEY not set
# Error: Field required
```

## Environment Detection

The settings class provides helper properties:

### `is_development` Property

Returns `True` if running in development (localhost Supabase):

```python
settings = get_settings()
if settings.is_development:
    print("Running in development mode")
```

### `is_docker` Property

Returns `True` if running inside Docker container:

```python
settings = get_settings()
if settings.is_docker:
    print("Running inside Docker")
```

### `get_supabase_url_for_container()` Method

Automatically adjusts Supabase URL for container environment:

```python
settings = get_settings()
url = settings.get_supabase_url_for_container()
# Inside Docker: localhost → kong:8000 or host.docker.internal
# Outside Docker: returns supabase_url unchanged
```

## Advanced Usage

### Reloading Settings

Useful for testing:

```python
from src.config import reload_settings

# Force reload from environment
settings = reload_settings()
```

### Safe Dumping (Masking Secrets)

```python
settings = get_settings()
safe_data = settings.model_dump_safe()
# Secrets are masked: {"openai_api_key": "***masked***"}
```

### Dependency Injection (FastAPI)

```python
from fastapi import Depends
from src.config import get_settings, Settings

@app.get("/info")
def get_info(settings: Settings = Depends(get_settings)):
    return {
        "pool_size": settings.runner_pool_size,
        "log_level": settings.log_level,
    }
```

## Configuration Profiles

### Development

```bash
# .env
SUPABASE_URL=http://localhost:54321
RUNNER_POOL_SIZE=2
OUTBOX_BATCH_SIZE=5
LOG_LEVEL=DEBUG
LOG_FORMAT_JSON=false
```

### Production

```bash
# .env
SUPABASE_URL=https://your-project.supabase.co
RUNNER_POOL_SIZE=10
RUNNER_ROTATE_EVERY=50
OUTBOX_BATCH_SIZE=20
OUTBOX_MAX_CONCURRENT=15
LOG_LEVEL=INFO
LOG_FORMAT_JSON=true
LANGSMITH_TRACING=true
```

### Testing

```bash
# .env.test
SUPABASE_URL=http://localhost:54321
RUNNER_POOL_SIZE=1
OUTBOX_BATCH_SIZE=2
LOG_LEVEL=WARNING
```

## Troubleshooting

### "Field required" Error

**Problem:** Required field not set.

**Solution:** Set the required environment variable:

```bash
export SUPABASE_SERVICE_ROLE_KEY=your-key
```

### "Ensure this value is greater than" Error

**Problem:** Value out of valid range.

**Solution:** Check the allowed range in Configuration Reference above.

### Settings Not Loading from .env

**Problem:** `.env` file not found or not loaded.

**Solution:**
1. Ensure `.env` file is in project root
2. Check file permissions
3. Verify no syntax errors in `.env`

### Docker Container Can't Reach Supabase

**Problem:** Localhost URLs don't work inside containers.

**Solution:** Use `get_supabase_url_for_container()` method (done automatically).

## Best Practices

1. **Always use `get_settings()`** - Don't create Settings() directly
2. **Don't hardcode defaults** - Use the Settings class defaults
3. **Document environment variables** - Update this guide when adding new settings
4. **Use validation** - Add field validators for complex constraints
5. **Mask secrets in logs** - Use `model_dump_safe()` for logging
6. **Test with different configs** - Use `reload_settings()` in tests

## Examples

### Example 1: Custom Pool Size

```bash
# Set via environment variable
export RUNNER_POOL_SIZE=8

# Or in .env file
RUNNER_POOL_SIZE=8
```

### Example 2: Production Configuration

```bash
# Production .env
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SERVICE_ROLE_KEY=prod-key-here
RUNNER_POOL_SIZE=10
RUNNER_ROTATE_EVERY=100
OUTBOX_MAX_CONCURRENT=20
LOG_LEVEL=INFO
LOG_FORMAT_JSON=true
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=your-langsmith-key
OPENAI_API_KEY=your-openai-key
COHERE_API_KEY=your-cohere-key
```

### Example 3: Debugging

```bash
# Debug configuration
LOG_LEVEL=DEBUG
RUNNER_POOL_SIZE=1
OUTBOX_POLL_INTERVAL=10.0
```

## Summary

The centralized configuration system provides:

- ✅ Type safety and validation
- ✅ Clear documentation
- ✅ Environment variable support
- ✅ Sensible defaults
- ✅ Single source of truth
- ✅ Easy testing and mocking
- ✅ Automatic Docker URL rewriting
- ✅ Secret masking for logs

