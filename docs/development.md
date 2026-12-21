# Development

Notes for anyone who forks the Funding Matcher and develops it further. The original repository is
a finished research result and is not actively maintained (see the
[project status](../README.md#project-status)), so build on your own fork.

## Before you start

Read [architecture.md](architecture.md) and, for the load-bearing choices,
[design-decisions.md](design-decisions.md). If you change one of those decisions, update the
corresponding entry. [FUTURE_WORK.md](../FUTURE_WORK.md) lists known limitations and ideas.

## Development setup

Prerequisites: Docker, [uv](https://docs.astral.sh/uv/), the
[Supabase CLI](https://supabase.com/docs/guides/cli), Node.js 20+ (for the web UI).

```bash
cp .env.example .env          # add your API keys
uv sync                       # Python 3.13 environment incl. dev tools
./scripts/dev_up.sh           # or ./scripts/dev_up.ps1 on Windows
```

Hot-reload front-end: `cd web-ui && npm install && npm run dev` (port 5173).

## Tests

```bash
uv run ruff check .            # lint
uv run pytest                 # unit tests, no infrastructure needed
cd web-ui && npm run build    # type-check + build the UI
```

CI (`.github/workflows/ci.yml`) runs both, plus a Docker build of the API and code-runner images.

## Conventions

- **Configuration** goes through `src.config.get_settings()` (Pydantic Settings); don't add new
  `os.environ.get()` calls. Document new settings in [CONFIGURATION.md](CONFIGURATION.md)
  and `.env.example`.
- **Async paths** (API routers, outbox workers) use `async def` and the async variants
  (`Retriever.aretrieve()`, `SearchPipeline.arun()`).
- **Datasets**: never hard-code a Milvus collection; it is always `programs_{dataset}`.
- **Schema changes** go into a new, re-runnable migration in `supabase/migrations/`. Changes to
  `funding_programs` need a matching review of the `funding_programs_emit_outbox()` trigger and the
  outbox workers.
- **Extraction traceability**: every extracted field is `{value, quote, reasoning}`, and `quote`
  must be verbatim from the input.
- **Prompts and UI are German** (the domain is German funding programs); code, comments and docs
  are English.
- Add tests for new logic and update the docs you touched.
