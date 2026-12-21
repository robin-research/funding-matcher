# Future work

Known limitations of the Funding Matcher and directions we would have taken next. The project has
ended and this list is not a plan; it is meant for anyone who builds on the code. Design notes for
the larger items live in [`docs/`](docs/README.md).

## Search & eligibility

- **Faster eligibility evaluation.** Eligibility code currently runs for every retrieved program
  (O(N) per query). Cheap wins: re-enable the `conformance_top_k` shortlist, add a per-program
  timeout, pre-filter by theme/dataset. See [eligibility-representation.md](docs/eligibility-representation.md).
- **Verifiable eligibility rules.** Nothing checks that the generated `check_eligibility()` matches
  the natural-language rule. Two possible directions (analysed in [eligibility-representation.md](docs/eligibility-representation.md)): LLM-authored eligibility *tests* as a
  correctness gate, or *rules-as-data* — a typed constraint DSL evaluated by a trusted interpreter.
- **Soft search parameters.** Funding amount, duration, rate and deadline as user-controlled filters
  (not eligibility). Design and pitfalls: [discriminative-search-parameters.md](docs/discriminative-search-parameters.md).
- **Robust location handling.** Better NUTS mapping of free-text locations and fallback strategies.
- **Local LLM option.** A configuration for running extraction and formalization on a local model.

## Data quality & maintenance

- **Visible enrichment failures.** A live program's codegen/tagging can fail without a trace
  (`funding_programs` has no status/error column, unlike staging); surface it and add a
  per-program "regenerate" control.
- **Triage resilience.** Pace retries in the change-triage worker so a sustained LLM outage cannot
  dead-letter a batch.
- **Scanned PDFs.** Store anchor + latest file for scanned or unreadable PDFs, which are compared
  by bytes only, and detect changes that affect only images.

## Engineering

- **Tests for the search core.** Unit tests cover freshness, triage, rescraper, ingestion and code
  validation; ranking, the runner pool and the runtime worker still need them, plus API-level
  integration tests.
- **Simpler local setup.** A single `docker-compose.yml` with profiles instead of one file per service.
- **Pool cleanup on shutdown.** Remove all runner containers when the API stops.
- **Worker status.** Endpoints reporting worker liveness, queue depth and recent outcomes.
- **Persistent advisor sessions.** Swap the in-memory LangGraph checkpointer for a Postgres one so
  chats survive API restarts.
