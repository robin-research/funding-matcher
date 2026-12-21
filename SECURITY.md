# Security

## Support

This repository is a finished research result and is **not actively maintained**: there are no
security updates, and dependencies are not kept current. If you deploy it, you are responsible for
updating dependencies and for securing your deployment. Read the threat model below first.

## Threat model in brief

ROBIN **executes LLM-generated Python code**: the formalizer turns each program's description into a
`check_eligibility()` function, and the search pipeline runs it. That code is treated as untrusted.

- Generated code is validated before it is stored (syntax, signature, a security stage that rejects
  dangerous constructs, and a trial execution) — see [`src/validation/`](src/validation/README.md).
- It runs only inside pre-started **code-runner containers**: `network=none`, read-only filesystem
  (tmpfs `/tmp` only), `cap_drop=ALL`, `no-new-privileges`, 128 MB memory / 0.5 CPU, non-root user.
  Python builtins are *not* restricted inside the container — **the container is the isolation
  boundary**.
- To manage that pool, the **API container mounts the Docker socket**, which is equivalent to root on
  the host. Run the API only on a host you control, and do not expose the Docker socket or the API's
  admin endpoints to untrusted networks.

Further points to be aware of when deploying:

- The API has **no authentication**. The `/ingest/*` endpoints (and the unlisted `/admin` UI) can
  modify program data; put them behind an authenticating reverse proxy.
- Scraped web pages and PDFs are untrusted input to LLM agents (scraper, change-triage, rescraper).
  Their prompts fence that content as data, but prompt injection cannot be ruled out — agent edits
  to program descriptions are audited and revertible (`funding_program_revisions`).
- The `SUPABASE_SERVICE_ROLE_KEY` bypasses row-level security; keep it server-side only.
