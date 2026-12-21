# Scraper assistant

Turns a funding program's **seed URLs** into structured, German per-program records
(`list[ScrapedProgram]`) using a LangGraph ReAct agent over the ScrapeGraph (SGAI)
tools. This is the ingestion front-end for `funding_programs`: the `scrape-worker`
(`src/ingestion/worker.py`) writes its output to the `scraped_programs` staging table for
curator approval, then promotion into `funding_programs` (where the existing outbox
triggers re-embed / re-tag / codegen). Full pipeline + ops: [docs/ingestion.md](../../../docs/ingestion.md).

This package is the **standalone core** — it has no database dependency. Run it
against a URL and it returns validated programs.

## Files

| File | Role |
|------|------|
| `schema.py` | `ScrapedProgram` + the terminal `EmitPrograms` tool (the agent's output contract). |
| `sgai_client.py` | The **only** module that talks to `scrapegraph-py`. Adapt it here if the SDK changes. |
| `tools.py` | `scrape_page` / `extract_page` tools — throttle, rate-limit retry and the context budget, all enforced in code. |
| `prompts.py` | The system prompt (scraping guidelines) + the per-job instruction prompt. |
| `graph.py` | The StateGraph (mirrors the extractor): `call_model ⇄ tools → respond`, with the fetch budget forcing `EmitPrograms`. |
| `state.py`, `configuration.py`, `config.yaml` | State schema, config loading, model + budget settings. |
| `run.py` | Standalone CLI: URL/jobs in → validated programs JSON out. |

## Output contract

The agent's answer is `list[ScrapedProgram]` (normally one program; several for a
split source page). It delivers that list by calling `EmitPrograms(programs=[...])`;
the graph validates the args and returns them as `state["agent_response"]`. The
markdown program body is the `description` field — everything else is metadata that
maps to `source_meta` downstream.

## Environment

| Var | Purpose |
|-----|---------|
| `SGAI_API_KEY` | ScrapeGraph — the scrape/extract backend. |
| `OPENROUTER_API_KEY` (or `OPENAI_API_KEY`) | The reasoning LLM (`google/gemini-3.1-flash-lite`). |

Optional tuning (defaults in parens): `SCRAPER_REQUEST_GAP_S` (6), `SCRAPER_RATELIMIT_WAIT_S` (60),
`SCRAPER_MAX_RETRIES` (2), `SCRAPER_SMALL_BYTES` (8 KiB — pages larger than this are returned
as a capped funding-relevant excerpt; `scrape_page` never auto-escalates to extraction).

Per-program budget is a **credit** budget (scrape = 1 credit, extract = 5), set per job by
its tier in `config.yaml` (`scraper_tiers`: sparsam 5 / standard 20 / gruendlich 40, the last
on `gemini-3.1-pro-preview`). `scraper.scrape_budget` (20) is the fallback when no tier is set.
These are at **parity with the rescraper** — both agents fetch the program's pages and may climb
a dead URL's parent path, so both need the same headroom.

## Robustness parity with the rescraper

The scraper and the rescraper share their graph scaffold (the rescraper imports the scraper's
budget accounting and `url_validation`) and, via `src/assistants/shared_writing.py`, their
judgment rules:

| Concern | Shared block | Scraper's framing |
|---|---|---|
| Dead link | `DEAD_LINK_REPAIR_RULES` | a stale **seed** 404s → climb its parent path for today's page, same host only, accept only if provably the same program (`<REPARATUR>`) |
| Untrusted input | `UNTRUSTED_CONTENT_RULES` | `<SICHERHEIT>` — the scraper reads arbitrary pages with no curated context, so it needs this at least as much |
| Process/meta text | `DESCRIPTION_WRITING_GUIDELINES` | never in `description`, only in `notes` |

Plus `status: needs_human` (content found but not safely attributable — kept and escalated rather
than guessed at or discarded), the caller-supplied `program_hint` (the expected program name, the
anchor for recognising the right page after a repair), and `consistency.py`, which enforces output
invariants in code the way `apply_rescrape` does for the rescraper: a success status with no
description, blank identity fields, duplicate references, or a confidence outranking its own status
are corrected downward, each leaving a line in `notes`.

Deliberately **not** shared: edit-don't-rewrite, the `updated`/`no_change_needed` outcome triad,
`replace_sources`/`remove_sources`, and the `base_sig` optimistic concurrency — the scraper authors
from scratch and has no prior state to preserve or conflict with.

## Run

```bash
uv sync                      # installs the dependencies
uv run python -m src.assistants.scraper.run "https://www.example.de/foerderprogramm/"
uv run python -m src.assistants.scraper.run --jobs jobs.json --out results.json
```

`jobs.json` is a list of `{ "provided_urls": [{ "url": "...", "comment": "..." }], "dataset": "default" }`
(`comment` is an optional curator hint).

## ScrapeGraph SDK

Verified against `scrapegraph-py==2.1.0`: `ScrapeGraphAI(api_key=...)` →
`client.scrape(url, formats=[MarkdownFormatConfig()])` (markdown at
`data.results["markdown"]["data"][0]`) and `client.extract(prompt, url=..., schema=...)`.
All SGAI access is isolated in `sgai_client.py` — if a future SDK version changes the
surface, that's the only file to adjust.
