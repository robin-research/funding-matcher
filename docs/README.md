# Documentation

## Getting started
- [operations.md](operations.md) — running the stack locally, seeding data, workers, maintenance commands, troubleshooting
- [CONFIGURATION.md](CONFIGURATION.md) — every environment variable and its default
- [api.md](api.md) — HTTP API overview, the `Project` model, request examples
- [development.md](development.md) — setup, tests and code conventions for forks

## How it works
- [architecture.md](architecture.md) — components, data flow, container pool, ranking, multi-dataset routing
- [design-decisions.md](design-decisions.md) — the *why* behind the load-bearing choices
- [eligibility-schema.md](eligibility-schema.md) — what an applicant/project is checked against
- [program-tagging.md](program-tagging.md) — GLiNER entity tagging and theme classification
- [web-ui.md](web-ui.md) — front-end components, hover-highlighting, the `/admin` panel

## Keeping program data fresh
- [ingestion.md](ingestion.md) — scraper agent: funder URLs → staged programs → curator promotion
- [freshness-detection.md](freshness-detection.md) — per-source change detection (HTML, JS pages, PDFs)
- [change-triage-agent.md](change-triage-agent.md) — the agent that keeps / adopts / ignores each detected change
- [rescraper.md](rescraper.md) — the agent that updates a program's description in place (revertible)
- [curator-change-review.md](curator-change-review.md) — the human review flow for changes

## Design notes (not implemented)
- [../FUTURE_WORK.md](../FUTURE_WORK.md) — known limitations and possible extensions
- [eligibility-representation.md](eligibility-representation.md) — current code-generation approach vs. eligibility tests vs. rules-as-data
- [discriminative-search-parameters.md](discriminative-search-parameters.md) — soft search filters (amount, duration, deadline) and their pitfalls

Component-level notes live next to the code: [`code-runner/`](../code-runner/README.md),
[`src/validation/`](../src/validation/README.md), [`src/assistants/scraper/`](../src/assistants/scraper/README.md),
[`src/assistants/change_triage/`](../src/assistants/change_triage/README.md),
[`src/assistants/rescraper/`](../src/assistants/rescraper/README.md),
[`outbox-vectorstore/`](../outbox-vectorstore/README.md), [`outbox-codegen/`](../outbox-codegen/README.md).
