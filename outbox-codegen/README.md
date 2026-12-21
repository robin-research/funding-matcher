# Code-generation outbox worker (`outbox-codegen`)

Consumes `program_codegen_outbox` events from Supabase, runs the LangGraph formalizer
(`src/assistants/formalizer/graph.py`) to turn a program's `description` into a validated
`check_eligibility()` function, writes it to `public.funding_programs.code`, and marks the events
as processed.

## Flow
1. An INSERT, or an UPDATE that changes `description`, on `funding_programs` emits an outbox row.
2. The worker claims rows via the `claim_program_codegen_outbox` RPC and runs the formalizer, which
   validates the generated code (syntax, security, signature, sandboxed execution; see
   [`src/validation/`](../src/validation/README.md)) and repairs it on failure.
3. The worker writes the code to `funding_programs.code` and stamps `code_generated_at`.

## Configuration
| Variable | Default (compose) | Purpose |
|---|---|---|
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | — | Database access (the service role bypasses RLS). |
| `OPENROUTER_API_KEY` / `OPENAI_API_KEY` | — | LLM for the formalizer (see `src/assistants/formalizer/config.yaml`). |
| `OUTBOX_POLL_INTERVAL` | `2.0` | Seconds between polls. |
| `OUTBOX_BATCH_SIZE` | `10` | Events claimed per poll. |
| `OUTBOX_FORMALIZATION_TIMEOUT` | `600.0` | Per-program wall-clock cap in seconds. |
| `RUNNER_POOL_*` | see compose file | The worker's own sandbox pool for the execution stage. |

All settings: [docs/CONFIGURATION.md](../docs/CONFIGURATION.md).

## Run
`scripts/dev_up.*` starts it. To run it on its own:

```bash
docker compose -f docker-compose.outbox-codegen.yaml up -d --build
```

The worker needs the Docker socket (mounted in the compose file) to start its sandbox containers.
