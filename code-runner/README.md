# Code runner (`robin-matcher-code-runner`)

The sandbox image in which the generated `check_eligibility()` functions run, both at search time
and during code validation. The code is LLM-generated, so this container is the isolation
boundary: see [SECURITY.md](../SECURITY.md).

## How it is used
- The API (and the `outbox-codegen` worker) keep a pool of pre-started runner containers
  (`src/runner/pool.py`) and rotate them after use.
- For each evaluation the pool sends a JSON payload on stdin: the applicant `Project` and the
  code of the candidate programs. `runtime_worker/main.py` executes each function against the
  project and prints the `EligibilityResult`s as JSON on stdout. The runner itself has no database
  or network access.

## Sandbox settings
Containers are started by the pool with `network_mode=none`, a read-only filesystem (64 MB `tmpfs`
at `/tmp` only), `cap_drop=ALL`, `no-new-privileges`, 128 MB memory, 0.5 CPU and a non-root user.

## Execution modes
`runtime_worker/config.yaml`:

| Key | Default | Meaning |
|---|---|---|
| `mode` | `auto` | `sequential`, `parallel_batch`, or `auto` (parallel from `auto_parallel_min` programs on). |
| `auto_parallel_min` | `2000` | Program count from which `auto` switches to parallel batches. |
| `check_timeout_seconds` | `10` | Timeout per batch in parallel mode. |
| `parallel_batch_size` | `1000` | Functions per worker process in parallel mode. |
| `parallel_max_workers` | `null` | Cap on worker processes (default: batches or CPU count). |

## Build
```bash
docker build -f code-runner/Dockerfile -t robin-matcher-code-runner .
```
`scripts/dev_up.*` builds it automatically.
