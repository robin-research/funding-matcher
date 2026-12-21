# Vector-store outbox worker (`outbox-vectorstore`)

Consumes `funding_program_outbox` events from Supabase and keeps the Milvus vector store in sync
with `public.funding_programs`: it embeds new or changed programs and deletes removed ones.

## How it works
- Claims events via the `claim_funding_program_outbox` RPC.
- Embeds the program text with the app's `Embedder` and upserts it with `ProgramVectorStore`
  (`src/vectorstore/`). Both are imported by path (`OUTBOX_EMBEDDER`, `OUTBOX_STORE`), so the worker
  stays decoupled from the app code.
- Each event's `payload.dataset` selects the Milvus collection `programs_{dataset}` (e.g.
  `programs_default`, `programs_scraped`). Collections are created on first use.
- For structured descriptions, only the thematic `##` sections are embedded; plain descriptions
  (e.g. loaded from a spreadsheet) are embedded unchanged.

## Configuration
| Variable | Default (compose) | Purpose |
|---|---|---|
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | — | Database access. |
| `COHERE_API_KEY` | — | Embeddings (see `src/vectorstore/embeddings.py`). |
| `MILVUS_URI` | `http://robin-milvus-standalone:19530` | Milvus endpoint on the `robin-milvus` network. |
| `OUTBOX_POLL_INTERVAL` | `2.0` | Seconds between polls. |
| `OUTBOX_BATCH_SIZE` | `64` | Events claimed per poll. |

All settings: [docs/CONFIGURATION.md](../docs/CONFIGURATION.md).

## Run
`scripts/dev_up.*` starts it. To run it on its own (Milvus must be running):

```bash
docker compose -f docker-compose.outbox-vectorstore.yaml up -d --build
```
