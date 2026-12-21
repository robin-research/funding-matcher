"""GLiNER-based tagging worker.

Reads from program_tagging_outbox, runs FundingExtractor on each program's
description, and writes the structured result back into the new
`tags` / `themes` / `tags_schema_version` / `tags_extracted_at` columns on
funding_programs.

Sequential single-worker by design: GLiNER on CPU saturates all cores within
one call, and batching is slower than sequential for ~600-1400 token inputs.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel
from supabase import Client, create_client

# Allow `from src.config import get_settings` to resolve. The Dockerfile copies
# the host repo's `src/` next to this package so the worker can reuse the
# centralized Settings.
_HERE = os.path.dirname(os.path.abspath(__file__))
_APP_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)

from .funding_extraction import FundingExtractor  # noqa: E402
from .funding_extraction.config import SCHEMA_VERSION  # noqa: E402

logger = logging.getLogger(__name__)


class TaggingOutboxRow(BaseModel):
    id: str
    aggregate_id: str
    event_type: str
    payload: Optional[Dict[str, Any]] = None
    attempts: int
    error: Optional[str] = None
    created_at: Optional[str] = None
    claimed_at: Optional[str] = None
    processed_at: Optional[str] = None


def init_supabase(settings) -> Client:
    url = settings.get_supabase_url_for_container()
    key = settings.supabase_service_role_key
    return create_client(url, key)


def wait_for_supabase(url: str, timeout_seconds: float = 60.0) -> None:
    start = time.time()
    deadline = start + timeout_seconds
    attempt = 0
    last_err: Exception | None = None
    probe = url.rstrip("/") + "/"
    while time.time() < deadline:
        attempt += 1
        try:
            with httpx.Client(timeout=httpx.Timeout(3.0, connect=3.0)) as c:
                r = c.get(probe)
                if r.status_code < 500:
                    logger.info("Supabase reachable at %s (attempt %d)", url, attempt)
                    return
        except Exception as e:
            last_err = e
        time.sleep(min(1.0 * attempt, 5.0))
    if last_err:
        logger.warning("Supabase not reachable after %.1fs at %s: %s", timeout_seconds, url, last_err)
    else:
        logger.warning("Supabase not reachable after %.1fs at %s", timeout_seconds, url)


def claim_batch(sb: Client, limit: int) -> List[TaggingOutboxRow]:
    resp = sb.rpc("claim_program_tagging_outbox", {"p_limit": limit}).execute()
    rows = resp.data or []
    return [TaggingOutboxRow(**row) for row in rows]


def mark_processed(sb: Client, row_id: str) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    sb.table("program_tagging_outbox").update(
        {"processed_at": now_iso, "error": None}
    ).eq("id", row_id).execute()


def mark_error(sb: Client, row_id: str, error: str) -> None:
    """Record error and unclaim so it can retry until p_max_attempts."""
    sb.table("program_tagging_outbox").update(
        {"error": error[:1000], "claimed_at": None}
    ).eq("id", row_id).execute()


def write_tags(
    sb: Client,
    program_id: str,
    tags: dict,
    themes: list[str],
) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    sb.table("funding_programs").update({
        "tags": tags,
        "themes": themes,
        "tags_schema_version": SCHEMA_VERSION,
        "tags_extracted_at": now_iso,
    }).eq("id", program_id).execute()


def write_staging_tags(sb: Client, staging_id: str, tags: dict, themes: list[str]) -> None:
    """Write tags back to a STAGING row (review-time generation)."""
    sb.table("scraped_programs").update({
        "generated_tags": tags,
        "generated_themes": themes,
        "tags_status": "done",
        "tags_error": None,
    }).eq("id", staging_id).execute()


def mark_staging_tags_error(sb: Client, staging_id: str, error: str) -> None:
    sb.table("scraped_programs").update({
        "tags_status": "error",
        "tags_error": error[:1000],
    }).eq("id", staging_id).execute()


def process_row(sb: Client, row: TaggingOutboxRow, extractor: FundingExtractor) -> None:
    payload = row.payload or {}
    # Review-time generation writes back to the staging row and never raises
    # (records the outcome on the row for the curator to see + retry).
    is_staging = payload.get("target") == "scraped_program"
    description = payload.get("description")

    if not description or not str(description).strip():
        if is_staging:
            write_staging_tags(sb, row.aggregate_id, tags={}, themes=[])
        else:
            logger.info("Row %s has empty description; clearing tags", row.id)
            write_tags(sb, row.aggregate_id, tags={}, themes=[])
        return

    title = payload.get("name") or ""
    url = payload.get("url")

    try:
        result = extractor.extract(title=title, body=str(description), url=url)
        # `tags` here is the inner FundingTags object — serialize it (without the
        # outer envelope) so the JSONB column stays compact.
        tags_dict = asdict(result.tags)
        themes = [t["label"] for t in tags_dict.get("theme", [])]
    except Exception as e:  # noqa: BLE001
        if is_staging:
            logger.exception("Staging tagging failed for %s", row.aggregate_id)
            mark_staging_tags_error(sb, row.aggregate_id, f"{type(e).__name__}: {e}")
            return
        raise

    if is_staging:
        write_staging_tags(sb, row.aggregate_id, tags=tags_dict, themes=themes)
    else:
        write_tags(sb, row.aggregate_id, tags=tags_dict, themes=themes)
    logger.info(
        "tagged %s=%s themes=%d entities=%d",
        "staging" if is_staging else "program",
        row.aggregate_id,
        len(themes),
        sum(len(tags_dict.get(k, [])) for k in (
            "funding_amount", "important_dates", "target_region", "eligible_applicant"
        )),
    )


def main() -> None:
    from src.config import get_settings  # type: ignore

    settings = get_settings()
    logging.basicConfig(level=settings.log_level)

    url = settings.get_supabase_url_for_container()
    logger.info("Using SUPABASE_URL=%s", url)
    wait_for_supabase(url, settings.supabase_wait_timeout)
    sb = init_supabase(settings)

    logger.info("Loading FundingExtractor (model + taxonomy)…")
    extractor = FundingExtractor()
    logger.info("FundingExtractor ready (schema_version=%s)", SCHEMA_VERSION)

    poll_interval = settings.outbox_poll_interval
    batch_size = settings.outbox_batch_size

    logger.info(
        "Starting tagger loop poll=%ss batch=%s",
        poll_interval, batch_size,
    )
    while True:
        try:
            rows = claim_batch(sb, batch_size)
            if not rows:
                time.sleep(poll_interval)
                continue

            logger.info("Claimed %d row(s)", len(rows))
            for row in rows:
                try:
                    process_row(sb, row, extractor)
                    mark_processed(sb, row.id)
                except Exception as e:
                    logger.exception("Failed to tag program=%s: %s", row.aggregate_id, e)
                    mark_error(sb, row.id, f"{type(e).__name__}: {e}")
        except Exception as e:
            logger.exception("Worker loop error: %s", e)
            time.sleep(min(poll_interval * 2, 30))


if __name__ == "__main__":
    main()
