# rescraper

Updates a program's **description in place** when the change-triage agent kept a source change as
**meaningful**. An *editor*, not an author: it takes the existing curated description + the kept
diffs (with triage's per-hunk notes) + the new source text and makes a **minimal, targeted** edit —
so the description never drifts far from the curated original the way a full re-scrape would.

Program-level, one decision for all the program's changed sources at once:

- `updated` — the change touches the description → returns the full updated Markdown; the apply path
  writes it (re-firing codegen/tag/embed), snapshots a revision, re-anchors the sources, clears
  *Veraltet*.
- `no_change_needed` — the change is page furniture / already covered (triage safety-net) → no write,
  but the new source state is accepted (re-anchor + clear *Veraltet*).
- `needs_human` — can't decide safely (ambiguous, program lifecycle, unreadable reference) → leaves
  the program flagged and records why.

Design & reasoning: **`docs/rescraper.md`** and `docs/design-decisions.md`.

```bash
# dry-run one program (print the decision + proposed description, write nothing)
uv run python -m src.assistants.rescraper.run <program_id> --dry-run

# apply
uv run python -m src.assistants.rescraper.run <program_id>
```

Needs `OPENROUTER_API_KEY` + `SGAI_API_KEY` (for the fetch fallback) + the Supabase env. Model +
budget tiers (`sparsam`/`standard`/`gruendlich`, default `standard`) mirror the scraper's — see
`config.yaml`. The `<BESCHREIBUNG>`/`<STIL>`/`<KONTAKTDATEN>` writing rules are shared verbatim with
the scraper via `src/assistants/shared_writing.py` (edit there, not here).

Event-driven: the triage runner enqueues a `program_rescrape_outbox` job when it keeps a hunk; the
resident `outbox-rescraper` worker (`src/freshness/rescrape_worker.py`) drains it. `run.py` is the
manual/dry-run entry point for tuning.

Layout: `graph.py` (budget ReAct, reuses the scraper's SGAI tools), `schema.py` (`EmitRescrape`),
`prompts.py` (edit framing + shared writing rules), `state.py`, `run.py` (CLI + apply).
