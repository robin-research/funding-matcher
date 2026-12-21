"""Scrape worker — claims jobs, runs the agent, writes to staging.

Mirrors the outbox-tagger loop (``claim_* RPC`` → process → mark_processed/mark_error)
but the source of work is the ``scrape_jobs`` input queue and the output goes to the
``scraped_programs`` staging table (NOT directly to ``funding_programs`` — promotion is
a separate, curator-approved step).

Low concurrency by design: the ScrapeGraph rate limit, not CPU, is the constraint, and
the agent's tools already throttle between requests. Run one process:

    uv run --env-file .env python -m src.ingestion.worker

Needs ``SGAI_API_KEY`` + ``OPENROUTER_API_KEY`` (the agent) and Supabase service creds.
"""

from __future__ import annotations

import datetime
import logging
import os
import signal
import time
from contextlib import contextmanager
from datetime import timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel
from supabase import Client, create_client

from src.assistants.scraper.graph import graph

logger = logging.getLogger(__name__)

# Gentle by default — the rate limit makes more than a couple of concurrent jobs
# counter-productive. One job at a time is the safe default.
_BATCH = int(os.environ.get("SCRAPE_WORKER_BATCH", "1"))
# Hard wall-clock cap per job so a hung / rate-limited LLM call can't keep a job
# "claimed" forever (Unix-only via SIGALRM; a no-op where it's unavailable, e.g. Windows dev).
_JOB_TIMEOUT_S = int(os.environ.get("SCRAPE_JOB_TIMEOUT_S", "240"))
# Re-claim window for stuck/errored jobs — also acts as the retry backoff so we don't
# hammer a rate-limited provider.
_CLAIM_STALE_S = int(os.environ.get("SCRAPE_CLAIM_STALE_S", "600"))


@contextmanager
def _time_limit(seconds: int):
    """Abort the wrapped block after `seconds` (SIGALRM, main thread, Unix only)."""
    sigalrm = getattr(signal, "SIGALRM", None)
    alarm = getattr(signal, "alarm", None)
    if seconds <= 0 or sigalrm is None or alarm is None:
        yield
        return

    def _handler(_signum, _frame):
        raise TimeoutError(f"job exceeded {seconds}s time limit")

    old = signal.signal(sigalrm, _handler)
    alarm(seconds)
    try:
        yield
    finally:
        alarm(0)
        signal.signal(sigalrm, old)


class ScrapeJobRow(BaseModel):
    id: str
    provided_urls: List[Dict[str, Any]] = []
    dataset: str = "default"
    tier: str = "standard"
    status: Optional[str] = None
    requested_by: Optional[str] = None
    attempts: int = 0
    error: Optional[str] = None
    created_at: Optional[str] = None
    claimed_at: Optional[str] = None
    processed_at: Optional[str] = None


def init_supabase(settings) -> Client:
    return create_client(
        settings.get_supabase_url_for_container(),
        settings.supabase_service_role_key,
    )


def claim_batch(sb: Client, limit: int) -> List[ScrapeJobRow]:
    resp = sb.rpc(
        "claim_scrape_jobs", {"p_limit": limit, "p_stale_seconds": _CLAIM_STALE_S}
    ).execute()
    return [ScrapeJobRow(**row) for row in (resp.data or [])]


def mark_done(sb: Client, job_id: str, result_count: int) -> None:
    now_iso = datetime.datetime.now(timezone.utc).isoformat()
    sb.table("scrape_jobs").update(
        {"processed_at": now_iso, "status": "done", "error": None, "result_count": result_count}
    ).eq("id", job_id).execute()


def mark_generating(sb: Client, job_id: str, result_count: int) -> None:
    """Scrape finished, but code/tag generation for the staged rows is still in
    flight. The job stays 'generating' until finalize_generating_jobs sees all its
    rows reach a terminal generation state — generation is part of the job."""
    sb.table("scrape_jobs").update(
        {"status": "generating", "error": None, "result_count": result_count}
    ).eq("id", job_id).execute()


def finalize_generating_jobs(sb: Client) -> None:
    """Flip 'generating' jobs to 'done' once every staged row has finished code +
    tag generation (status done|error). Runs every loop tick (cheap)."""
    jobs = (
        sb.table("scrape_jobs").select("id,result_count").eq("status", "generating").limit(100).execute().data
    ) or []
    for job in jobs:
        rows = (
            sb.table("scraped_programs").select("code_status,tags_status").eq("job_id", job["id"]).execute().data
        ) or []
        terminal = {"done", "error"}
        if rows and not all(
            r.get("code_status") in terminal and r.get("tags_status") in terminal for r in rows
        ):
            continue  # still generating
        mark_done(sb, job["id"], job.get("result_count") or len(rows))
        logger.info("job=%s generation complete -> done", job["id"])


def mark_error(sb: Client, job_id: str, error: str) -> None:
    """Record the error but KEEP claimed_at, so the job is only re-claimed after the
    stale window — a natural backoff that avoids hammering a rate-limited provider.
    It retries until p_max_attempts, then stays 'error'."""
    sb.table("scrape_jobs").update(
        {"error": error[:1000], "status": "error"}
    ).eq("id", job_id).execute()


def _program_to_row(program, job: ScrapeJobRow) -> Dict[str, Any]:
    """Map a ScrapedProgram (model_dump dict) to a scraped_programs row."""
    p = program.model_dump() if hasattr(program, "model_dump") else dict(program)
    source_meta = {
        # The curator's input seeds (with their comments) are authoritative — store
        # them from the job rather than the agent's echo so comments are preserved.
        "provided_urls": job.provided_urls,
        "sources": p.get("sources"),
        "notes": p.get("notes"),
    }
    # url = the ranked main source (sources[0]); the schema guarantees >=1 source, but
    # fall back to the first job seed defensively (scraped_programs.url is NOT NULL).
    srcs = p.get("sources") or []
    url = srcs[0].get("url") if srcs else None
    if not url and job.provided_urls:
        first = job.provided_urls[0]
        url = first.get("url") if isinstance(first, dict) else str(first)
    return {
        "job_id": job.id,
        "name": p["name"],
        "organization": p["organization"],
        "url": url,
        "description": p.get("description"),
        "language": "de",
        "group_id": p.get("group_id"),
        "dataset": job.dataset,
        "tier": job.tier,  # pipeline tier flows to review-time codegen
        "source_meta": source_meta,
        "scrape_status": p.get("status"),
        "confidence": p.get("confidence"),
        "review_status": "pending",
    }


def process_job(sb: Client, job: ScrapeJobRow) -> int:
    """Run the agent for one job and insert its programs into staging.

    Returns the number of staging rows written.
    """
    state = {
        "messages": [],
        "provided_urls": job.provided_urls,
        "dataset": job.dataset,
        "tier": job.tier,
        "extracted_at": datetime.date.today().isoformat(),
    }
    with _time_limit(_JOB_TIMEOUT_S):
        result = graph.invoke(state, config={"recursion_limit": 30})
    emitted = result.get("agent_response")
    programs = list(emitted.programs) if emitted is not None else []

    rows = [_program_to_row(p, job) for p in programs]
    if rows:
        sb.table("scraped_programs").insert(rows).execute()
    logger.info("job=%s produced %d program(s)", job.id, len(rows))
    return len(rows)


def main() -> None:
    from src.config import get_settings

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level),
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    sb = init_supabase(settings)
    poll_interval = settings.outbox_poll_interval

    logger.info("Starting scrape worker (batch=%d, poll=%ss)", _BATCH, poll_interval)
    while True:
        try:
            # Promote any 'generating' jobs whose staged rows finished generating.
            finalize_generating_jobs(sb)

            jobs = claim_batch(sb, _BATCH)
            if not jobs:
                time.sleep(poll_interval)
                continue
            logger.info("Claimed %d job(s)", len(jobs))
            for job in jobs:
                try:
                    count = process_job(sb, job)
                    # Scrape done → generation begins (auto-gen trigger). Hold the job
                    # in 'generating' until its rows finish; a row-less job is done now.
                    if count > 0:
                        mark_generating(sb, job.id, count)
                    else:
                        mark_done(sb, job.id, 0)
                except Exception as e:  # noqa: BLE001
                    logger.exception("Failed scrape job=%s: %s", job.id, e)
                    mark_error(sb, job.id, f"{type(e).__name__}: {e}")
        except Exception as e:  # noqa: BLE001
            logger.exception("Worker loop error: %s", e)
            time.sleep(min(poll_interval * 2, 30))


if __name__ == "__main__":
    main()
