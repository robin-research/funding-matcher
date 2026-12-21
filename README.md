# ROBIN Funding Matcher

**Find the funding programs a project is actually eligible for — and keep the program data from going stale.**

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.13](https://img.shields.io/badge/python-3.13-blue.svg)](https://www.python.org/downloads/)

The Funding Matcher is one of the tools developed in the research project
[ROBIN](#acknowledgements). It matches a free-text project idea against a corpus of (German)
funding programs. Instead of only ranking programs by similarity, it **checks eligibility**: an
LLM turns each program's conditions into an executable `check_eligibility()` function, and every
candidate program is evaluated against the applicant's project in a sandboxed container. Results
come back as *eligible*, *ineligible* or *needs review*, with the reasons and with the missing
facts that would settle the open cases.

A second set of agents keeps the corpus current: they scrape funder pages into structured
programs, monitor every source page and PDF for changes, triage which changes matter, and update
program descriptions in place — revertibly, and with a human curator in the loop.

<p align="center">
  <img src="docs/images/demo-search.webp" alt="Demo of the search: a project is described in free text, the extracted fields are checked, and the matching programs are shown with the conditions that are met and the points to check.">
  <br>
  <sub><b>Search</b> — describe the project, check the extracted facts, and see for each program
  what is fulfilled and what to check („Erfüllt" / „Hinweise").<br>
  All demos were recorded on the project's demo instance, which uses its own program corpus (not part
  of this repository). The user interface is in German.</sub>
</p>

## What it does

The Funding Matcher has two sides that share one program database: a **search system** for
citizens and initiatives, and a **curation system** that keeps the program data correct and up to
date.

### Finding programs — for citizens and initiatives

**Ranker.** You describe your project in your own words. The matcher extracts the facts that decide
eligibility (where the project takes place, who applies, legal form, non-profit status, whether it
has started) and shows them for checking, each backed by the sentence it came from. It then checks
every candidate program against them and ranks the results: for each program it lists what is
fulfilled and what still needs checking. When a condition can't be decided from the description,
the program stays visible as *needs review* instead of being silently dropped (see the demo above).

**Chatbot.** „Klären" on a result opens an AI advisor that assesses how well the project fits that
program: strengths, obstacles and open questions. Follow-up questions work like a chat, and
programs can be mentioned to compare them.

<p align="center">
  <img src="docs/images/demo-advisor.webp" alt="Demo of the AI advisor: the Klären button checks the project against one program's conditions, followed by a chat question about the funding amount.">
  <br>
  <sub><b>AI advisor</b> — „Klären" assesses the fit with one program; a follow-up question works like a
  chat.</sub>
</p>

### Keeping the data current — for curators

Funding programs change: deadlines move, amounts change, pages disappear. Maintaining hundreds of
programs by hand doesn't scale, so agents do the routine work and curators keep control in the
curation panel (`/admin`).

**Scraper.** A curator enters a funder's web page; an agent reads it (including linked pages and
PDFs) and drafts a structured program entry with its sources. The curator reviews the draft,
sees possible duplicates, and approves it as a new program or as an update of an existing one.

<p align="center">
  <img src="docs/images/demo-ingest.webp" alt="Demo of adding a program: a funder's URL is entered, the agent drafts the program, a possible duplicate is detected, and the curator reviews and approves the entry.">
  <br>
  <sub><b>Adding a program</b> — enter a funder's link, the agent drafts the entry, a possible duplicate
  is detected, and the curator reviews and approves it.</sub>
</p>

**Watcher.** Every source page and PDF is checked daily. Changes are judged over time, so a
date ticker or a news teaser doesn't raise an alarm. An agent decides for each changed passage
whether it matters for the program; relevant changes are written into the description by a second
agent, and every update is logged and can be reverted item by item. Large changes, such as a page
that has lost most of its content, wait for a curator's decision. How a curator reviews a change
(with a demo): [docs/curator-change-review.md](docs/curator-change-review.md).

## Project status

This repository is the published result of the research project ROBIN (2024–2026). It is shared
**as is and is not actively maintained**: we don't plan further development, and issues or pull
requests may not get a response. You are welcome to fork it and adapt it to your needs under the
[MIT License](LICENSE).

## Under the hood

1. **Extract** — a LangGraph agent turns the project text into a structured `Project` (location as
   NUTS code, applicant type, legal form, non-profit status, …). Every field carries a verbatim
   quote and reasoning, which the UI uses for hover highlighting.
2. **Retrieve** — hybrid dense (Cohere) + BM25 search in Milvus.
3. **Check** — when a program is added or changed, an LLM turns its conditions into a
   `check_eligibility()` function, which is validated before it is stored. At search time each
   candidate's function runs in a pool of locked-down Docker containers (no network, read-only,
   no capabilities, 128 MB).
4. **Rank** — eligible programs first, then by evidence and relevance.
5. **Clarify** — a chat advisor answers follow-up questions about the results.

Behind the scenes, Postgres triggers feed outbox workers that embed, tag and formalize every new
or changed program, and the curation agents (scraper, change triage, rescraper) write through the
same audited path as a human curator. See [docs/architecture.md](docs/architecture.md) for the
full picture and diagram, and [docs/design-decisions.md](docs/design-decisions.md) for why it is
built this way.

## Quick start

**Prerequisites:** Docker, [uv](https://docs.astral.sh/uv/), the
[Supabase CLI](https://supabase.com/docs/guides/cli), and API keys for:

| Key | Used for | Required |
|---|---|---|
| `OPENROUTER_API_KEY` (or `OPENAI_API_KEY`) | LLM calls — extraction, code generation, agents | yes |
| `COHERE_API_KEY` | Embeddings for retrieval | yes |
| `OPENCAGE_API_KEY` | Geocoding project locations to NUTS regions | yes |
| `SGAI_API_KEY` ([ScrapeGraph AI](https://scrapegraphai.com)) | Scraper ingestion, freshness checks of JS-only pages | for ingestion / freshness |

```bash
git clone https://github.com/robin-research/funding-matcher.git && cd funding-matcher
cp .env.example .env            # fill in the keys above
uv run -- supabase start        # then copy the service_role key from `supabase status` into .env

./scripts/dev_up.sh             # macOS / Linux / Git Bash
./scripts/dev_up.ps1            # Windows PowerShell
```

`dev_up` builds the images and starts Supabase, Milvus, the API, the workers and the web UI. The
database is seeded with **10 fictional example funding programs** ([`db_seed/`](db_seed/README.md));
give the workers a minute to embed them and generate their eligibility code.

| | |
|---|---|
| Web UI | http://localhost:3030 |
| API (Swagger) | http://localhost:8030/docs |
| Curation panel | http://localhost:3030/admin |
| Supabase Studio | http://localhost:54323 |
| Milvus GUI (Attu) | http://localhost:8001 |

Try it:

```bash
curl -X POST http://localhost:8030/matching/search -H "Content-Type: application/json" \
  -d '{"text": "Wir sind eine Nachbarschaftsinitiative in München und planen einen Gemeinschaftsgarten."}'
```

Stop everything with `./scripts/dev_down.sh` (or `.ps1`). The programs, prompts and UI are in
German, so German input works best.

## Data

This repository contains the **software only, no real funding-program data**. The bundled
programs in [`db_seed/example_programs.json`](db_seed/example_programs.json) are fictional (funders
marked *fiktiv*, URLs under `example.org`) and exist only so the system can be tried out end to end.
To use the matcher for real, load your own program corpus, either from a JSON or Excel file or
by scraping funder pages with the ingestion agents. See [db_seed/README.md](db_seed/README.md) and
[Operations](docs/operations.md#supabase).

## Repository layout

```
src/
  api/              FastAPI app and routers
  search/           retrieval, conformance evaluation, ranking
  runner/           sandboxed code-runner container pool
  assistants/       LangGraph agents: extractor, formalizer, advisor,
                    scraper, change_triage, rescraper
  validation/       checks for generated eligibility code
  ingestion/        scrape worker + curation data access
  freshness/        source monitoring, triage and rescrape workers
  vectorstore/      Milvus integration
  tools/            geolocation (NUTS) and other agent tools
models/             shared Pydantic models (Project, EligibilityResult)
code-runner/        image that executes eligibility code
outbox-*/           async workers: vectorstore, codegen, tagger (GLiNER)
supabase/           migrations + seed
db_seed/            example programs and seed tooling
web-ui/             React + TypeScript + Vite front-end
scripts/            dev_up / dev_down and maintenance scripts
docs/               documentation
```

## Documentation

Start at [docs/README.md](docs/README.md). Highlights:

- [Operations](docs/operations.md) — running, seeding, workers, troubleshooting
- [Configuration](docs/CONFIGURATION.md) — all environment variables
- [HTTP API](docs/api.md)
- [Ingestion](docs/ingestion.md), [freshness detection](docs/freshness-detection.md),
  [change triage](docs/change-triage-agent.md), [rescraper](docs/rescraper.md)

## Development

```bash
uv sync                          # Python 3.13 + dev dependencies
uv run ruff check .              # lint
uv run pytest                    # unit tests (no infrastructure needed)
cd web-ui && npm install && npm run dev   # UI with hot reload on :5173
```

See [docs/development.md](docs/development.md) for setup and code conventions, and
[FUTURE_WORK.md](FUTURE_WORK.md) for known limitations and ideas for extending the tool.

## Security

The Funding Matcher runs LLM-generated code. It is validated and executed only inside isolated
containers, but the API needs access to the Docker socket and has no built-in authentication —
read [SECURITY.md](SECURITY.md) before deploying it anywhere but your own machine.

## Acknowledgements

This work was supported by the research project **ROBIN** (*Resilience by orchestrating
citizen-driven innovation through digital platforms in urban-rural constellations*, grant no.
KON-23-039) at the [bidt – Bavarian Research Institute for Digital Transformation](https://en.bidt.digital/research-project/resilience-by-citizen-driven-innovation-through-digital-platforms/)
([project page at fortiss](https://www.fortiss.org/forschung/projekte/detail/robin)).

<p align="center">
  <a href="https://en.bidt.digital/research-project/resilience-by-citizen-driven-innovation-through-digital-platforms/"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/bidt-white.png"><img src="docs/images/logos/bidt.png" alt="bidt – Bavarian Research Institute for Digital Transformation" height="44" align="middle"></picture></a>
</p>

The Funding Matcher is a joint result of the three ROBIN partners:

- **[FAU Erlangen-Nürnberg](https://www.fau.de/)** carried out the interviews, workshops and
  demonstrations with civic initiatives and municipalities from which the system's requirements
  were derived.
- **[Universität Bamberg](https://www.uni-bamberg.de/)** contributed the urban–rural perspective and
  the funding-program data collected in the project, which formed the first data basis during
  development (not part of this repository).
- **[fortiss](https://www.fortiss.org/)** designed and developed the software.

<p align="center">
  <a href="https://www.fortiss.org/"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/fortiss-white.svg"><img src="docs/images/logos/fortiss.svg" alt="fortiss" height="64" align="middle"></picture></a>
  &nbsp;&nbsp;&nbsp;&nbsp;
  <a href="https://www.fau.de/"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/fau-white.svg"><img src="docs/images/logos/fau.svg" alt="Friedrich-Alexander-Universität Erlangen-Nürnberg" height="40" align="middle"></picture></a>
  &nbsp;&nbsp;&nbsp;&nbsp;
  <a href="https://www.uni-bamberg.de/"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/uni-bamberg-white.svg"><img src="docs/images/logos/uni-bamberg.svg" alt="Otto-Friedrich-Universität Bamberg" height="80" align="middle"></picture></a>
</p>

## Third-party data and models

- **NUTS regions.** [`src/tools/geolocation/data/`](src/tools/geolocation/data/README.md) contains
  NUTS 2024 codes and names from Eurostat/GISCO, © European Union.
- **Tagging model.** The `outbox-tagger` image downloads
  [GLiNER2 (`fastino/gliner2-base-v1`)](https://huggingface.co/fastino/gliner2-base-v1) from Hugging
  Face at build time (Apache License 2.0). The model is not part of this repository.
- **External services.** LLMs (via OpenRouter or OpenAI), embeddings (Cohere), geocoding (OpenCage,
  based on © OpenStreetMap contributors) and web extraction (ScrapeGraphAI) are called with your own
  API keys and are subject to the providers' terms.
- **Logos.** The logos in [`docs/images/logos/`](docs/images/logos/) are trademarks of bidt, fortiss,
  FAU and Universität Bamberg. They are used to credit the funder and the partners and are not
  covered by the MIT License.

## Citing

If you use the Funding Matcher in research, please cite it via [CITATION.cff](CITATION.cff) (GitHub
shows a "Cite this repository" button).

## License

[MIT](LICENSE) © fortiss GmbH
