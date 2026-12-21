# DB Seed

Tools and example data for loading funding programs into `funding_programs`.

## Bundled example data

`example_programs.json` holds **10 fictional German funding programs**. The funders are invented
(marked *fiktiv*) and the URLs point to the reserved `example.org` domain. The regions they target
(e.g. Bayern, Oberfranken, Deutschland) are real, so the NUTS geolocation works on them. The file is
the source of the committed `supabase/seed.sql`, so `supabase db reset` (and therefore
`scripts/dev_up.*`) loads it automatically under the dataset `default`, which is the default
dataset of the API and UI.

**No real program data is part of this repository.** The examples are only there to try the
system out end to end. To work with real programs, bring your own corpus, either as a JSON/Excel
file (below) or by scraping funder pages with the ingestion agents
([docs/ingestion.md](../docs/ingestion.md)), and keep it out of version control.

## Generating a seed

`generate_seed.py` writes a **dataset-scoped** `supabase/seed.sql`: it deletes only rows of the
target dataset, then inserts (with `ON CONFLICT DO NOTHING`), so datasets can be (re)loaded
independently.

```bash
# the bundled examples (this is what supabase/seed.sql contains)
uv run python db_seed/generate_seed.py --use-example-data

# your own programs, as a JSON array in the same shape as example_programs.json
uv run python db_seed/generate_seed.py --from-json my_programs.json --dataset my_dataset

# an Excel sheet, one program per row (column layout: see load_rows_from_xlsx)
uv run python db_seed/generate_seed.py --from-xlsx programs.xlsx --dataset my_dataset

# scraper output (see below)
uv run python db_seed/generate_seed.py --from-scraped db_seed/scraped_programs.jsonl --dataset my_dataset
```

Apply it to a running local database (or run `supabase db reset`, which also re-applies migrations):

```bash
docker exec -i supabase_db_robin-funding-matcher psql -v ON_ERROR_STOP=1 -U postgres -d postgres < supabase/seed.sql
```

The INSERT triggers enqueue every program, so the running outbox workers embed it into Milvus
(`programs_{dataset}`), tag it, and generate its eligibility code.

## Building a corpus with the scraper

`scrape_to_jsonl.py` runs the LangGraph scraper agent over a harvest list — a JSONL with one
`{title, source_url, provided_urls: [{text, url}]}` entry per program — and writes one
`ScrapedProgram` per line. It is resumable and needs `OPENROUTER_API_KEY` and `SGAI_API_KEY`:

```bash
uv run --env-file .env python db_seed/scrape_to_jsonl.py --input harvest.jsonl --limit 50
```

For curated, one-at-a-time ingestion use the `/admin` panel instead ([docs/ingestion.md](../docs/ingestion.md)).
