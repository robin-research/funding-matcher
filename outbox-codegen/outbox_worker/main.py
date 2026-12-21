import os
import sys
import time
import asyncio
import logging
from typing import Any, Dict, List, Optional
import httpx

from pydantic import BaseModel
from supabase import create_client, Client
from langchain_core.runnables import RunnableConfig

def get_formalizer_graph():
    """Import and return the formalizer graph from the app after adjusting sys.path."""
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    app_root = os.path.abspath(os.path.join(root, ".."))
    if app_root not in sys.path:
        sys.path.insert(0, app_root)
    from src.assistants.formalizer.graph import graph  # type: ignore
    logger.info("Imported formalizer graph successfully")
    return graph




logger = logging.getLogger(__name__)


class CodegenOutboxRow(BaseModel):
    id: str
    aggregate_id: str
    event_type: str
    payload: Optional[Dict[str, Any]] = None
    attempts: int
    error: Optional[str] = None
    created_at: Optional[str] = None
    claimed_at: Optional[str] = None
    processed_at: Optional[str] = None


def init_supabase(settings=None) -> Client:
    """Initialize Supabase client with settings."""
    if settings is None:
        # Fallback to env vars if settings not provided (backward compatibility)
        from src.config import get_settings
        settings = get_settings()
    url = settings.get_supabase_url_for_container()
    key = settings.supabase_service_role_key
    return create_client(url, key)


def wait_for_supabase(url: str, timeout_seconds: float = 60.0) -> None:
    start = time.time()
    deadline = start + timeout_seconds
    attempt = 0
    probe = url.rstrip("/") + "/"
    while time.time() < deadline:
        attempt += 1
        try:
            with httpx.Client(timeout=httpx.Timeout(3.0, connect=3.0)) as c:
                r = c.get(probe)
                if r.status_code < 500:
                    logger.info("Supabase reachable at %s (attempt %d)", url, attempt)
                    return
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(min(1.0 * attempt, 5.0))
    try:
        msg = f"Supabase not reachable after {timeout_seconds:.1f}s at {url}"
        if last:
            msg += f": last error: {last}"
        logger.warning(msg)
    except Exception:
        logger.warning("Supabase not reachable after %.1fs at %s", timeout_seconds, url)


def claim_batch(sb: Client, limit: int) -> List[CodegenOutboxRow]:
    resp = sb.rpc("claim_program_codegen_outbox", {"p_limit": limit}).execute()
    rows = resp.data or []
    return [CodegenOutboxRow(**row) for row in rows]


def mark_processed(sb: Client, ids: List[str]) -> None:
    if not ids:
        return
    from datetime import datetime, timezone

    now_iso = datetime.now(timezone.utc).isoformat()
    sb.table("program_codegen_outbox").update({"processed_at": now_iso}).in_("id", ids).execute()


def mark_error(sb: Client, id: str, error: str) -> None:
    """Mark program as error and unclaim it for immediate retry."""
    sb.table("program_codegen_outbox").update({
        "error": error,
        "claimed_at": None  # Unclaim so it can be retried immediately
    }).eq("id", id).execute()


def update_program_code(sb: Client, program_id: str, code: str) -> None:
    # Simple direct update; we assume service role key bypasses RLS.
    # Stamp code_generated_at so a later promote/insert of this row won't
    # re-trigger codegen (the INSERT trigger skips when this marker is set).
    from datetime import datetime, timezone
    sb.table("funding_programs").update({
        "code": code,
        "code_generated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", program_id).execute()


def update_staging_code(sb: Client, staging_id: str, code: str) -> None:
    """Write generated code back to a STAGING row (review-time generation)."""
    from datetime import datetime, timezone
    sb.table("scraped_programs").update({
        "generated_code": code,
        "code_status": "done",
        "code_error": None,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", staging_id).execute()


def mark_staging_error(sb: Client, staging_id: str, error: str) -> None:
    sb.table("scraped_programs").update({
        "code_status": "error",
        "code_error": error[:1000],
    }).eq("id", staging_id).execute()


def run_formalizer(specification: str, program_id: str, outbox_row_id: str, tier: str = "sparsam") -> dict:
    """Run formalizer graph which now includes validation.

    ``tier`` selects the code-generation settings (model / retries / tokens); it is
    carried on the outbox payload and defaults to 'sparsam' (the current behaviour).

    Returns:
        dict with keys: code, validation_passed, validation_errors, validation_warnings, retry_count

    Raises:
        RuntimeError: If graph output is malformed
        ValueError: If code generation or validation fails
    """
    import uuid

    run_id = uuid.uuid4()
    inputs = {"specification": specification}
    conf = RunnableConfig(
        run_id=run_id,
        configurable={"tier": tier},
        tags=["formalization", "code-generation", "eligibility-check"],
        metadata={
            "component": "formalizer",
            "source": "outbox-worker",
            "program_id": program_id,
            "outbox_row_id": outbox_row_id,
            "tier": tier,
        },
    )
    graph = get_formalizer_graph()

    logger.info("Invoking formalizer program_id=%s run_id=%s", program_id, run_id)
    try:
        out = graph.invoke(inputs, conf)  # type: ignore
    except Exception as e:
        logger.exception(
            "Formalizer graph execution failed program_id=%s run_id=%s: %s",
            program_id, run_id, e,
        )
        raise RuntimeError(f"Formalizer graph execution failed: {type(e).__name__}: {str(e)}") from e

    logger.info("Formalizer graph completed program_id=%s run_id=%s", program_id, run_id)

    # Extract output fields with defensive checks
    if isinstance(out, dict):
        code = out.get("code", "")
        validation_passed = out.get("validation_passed", False)
        validation_errors = out.get("validation_errors", [])
        validation_warnings = out.get("validation_warnings", [])
        retry_count = out.get("retry_count", 0)
    else:
        code = getattr(out, "code", "")
        validation_passed = getattr(out, "validation_passed", False)
        validation_errors = getattr(out, "validation_errors", [])
        validation_warnings = getattr(out, "validation_warnings", [])
        retry_count = getattr(out, "retry_count", 0)

    # Validate that we got meaningful output
    if not code or not code.strip():
        error_msg = "Formalizer produced empty code"
        if validation_errors:
            error_msg += f": {'; '.join(validation_errors[:2])}"
        raise ValueError(error_msg)

    return {
        "code": code,
        "validation_passed": validation_passed,
        "validation_errors": validation_errors,
        "validation_warnings": validation_warnings,
        "retry_count": retry_count,
    }


async def process_row(sb: Client, row: CodegenOutboxRow) -> None:
    """Process a single outbox row asynchronously.

    Runs blocking operations (formalizer with validation, DB) in thread pool.
    Validation is now integrated into the formalizer graph.
    """
    payload = row.payload or {}
    # `target == 'scraped_program'` → review-time generation: write the code back
    # to the STAGING row and never raise (a failure is recorded on the row for the
    # curator to see + retry, rather than looping the outbox).
    is_staging = payload.get("target") == "scraped_program"
    description = payload.get("description")
    tier = payload.get("tier") or "sparsam"  # pipeline tier → codegen settings
    if not description:
        if is_staging:
            await asyncio.to_thread(mark_staging_error, sb, row.aggregate_id, "Keine Beschreibung vorhanden")
        else:
            logger.info("Row %s has no description; skipping", row.id)
        return

    if is_staging:
        logger.info("Generating code for staging %s via formalizer", row.aggregate_id)
        try:
            result = await asyncio.to_thread(run_formalizer, description, row.aggregate_id, row.id, tier)
            if not result["validation_passed"]:
                raise ValueError("; ".join(result["validation_errors"]) or "Validierung fehlgeschlagen")
            await asyncio.to_thread(update_staging_code, sb, row.aggregate_id, result["code"])
            logger.info("Staging %s code generated (%d chars)", row.aggregate_id, len(result["code"]))
        except Exception as e:  # noqa: BLE001 - record on the row, don't loop the outbox
            logger.exception("Staging codegen failed for %s", row.aggregate_id)
            await asyncio.to_thread(mark_staging_error, sb, row.aggregate_id, f"{type(e).__name__}: {e}")
        return

    logger.info("Generating code for program %s via formalizer (with integrated validation)", row.aggregate_id)

    # Run formalizer in thread pool (blocking LLM call with integrated validation loop)
    result = await asyncio.to_thread(run_formalizer, description, row.aggregate_id, row.id, tier)

    code = result["code"]
    validation_passed = result["validation_passed"]
    validation_errors = result["validation_errors"]
    validation_warnings = result["validation_warnings"]
    retry_count = result["retry_count"]

    if not validation_passed:
        # Log validation errors
        error_summary = "; ".join(validation_errors)
        logger.error(
            "Code validation failed for program %s after %d attempts: %s",
            row.aggregate_id,
            retry_count,
            error_summary
        )
        # Raise exception to trigger error marking in the outbox
        raise ValueError(f"Code validation failed after {retry_count} attempts: {error_summary}")

    # Log any warnings (non-fatal)
    if validation_warnings:
        warning_summary = "; ".join(validation_warnings)
        logger.warning(
            "Code validation completed with warnings for program %s (after %d attempts): %s",
            row.aggregate_id,
            retry_count,
            warning_summary
        )

    # Only store validated code (blocking DB call, run in thread pool)
    await asyncio.to_thread(update_program_code, sb, row.aggregate_id, code)
    logger.info(
        "Updated program %s code (%d chars) - validation: passed after %d attempts",
        row.aggregate_id,
        len(code),
        retry_count
    )


async def worker_task(
    worker_id: int,
    sb: Client,
    queue: asyncio.Queue,
    formalization_timeout: float,
    stats: dict
) -> None:
    """Single worker that processes programs from queue.

    Each worker loops forever, processing one program at a time.
    This provides natural backpressure - workers only pull from
    queue when ready to process.

    Args:
        worker_id: Worker identifier for logging
        sb: Supabase client
        queue: Queue to get programs from
        formalization_timeout: Timeout per program
        stats: Shared dict for statistics tracking
    """
    logger.info("Worker %d started", worker_id)

    while True:
        try:
            # Block until program available in queue
            # This is the key: worker only pulls when ready!
            row = await queue.get()

            start_time = time.time()

            try:
                # Process with timeout
                await asyncio.wait_for(
                    process_row(sb, row),
                    timeout=formalization_timeout
                )

                # Mark as processed immediately on success
                await asyncio.to_thread(mark_processed, sb, [row.id])

                elapsed = time.time() - start_time
                stats['successful'] += 1
                stats['total_time'] += elapsed

                logger.info(
                    "✓ [Worker %d] Program %s processed in %.2fs (total: %d successful, %d failed)",
                    worker_id,
                    row.aggregate_id,
                    elapsed,
                    stats['successful'],
                    stats['failed']
                )

            except asyncio.TimeoutError:
                error_msg = f"Formalization timed out after {formalization_timeout}s"
                await asyncio.to_thread(mark_error, sb, row.id, error_msg)

                stats['failed'] += 1
                stats['timeouts'] += 1

                logger.error(
                    "⏰ [Worker %d] Program %s timed out after %ss (total: %d successful, %d failed, %d timeouts)",
                    worker_id,
                    row.aggregate_id,
                    formalization_timeout,
                    stats['successful'],
                    stats['failed'],
                    stats['timeouts']
                )

            except Exception as e:
                error_msg = str(e)[:1000]
                await asyncio.to_thread(mark_error, sb, row.id, error_msg)

                stats['failed'] += 1

                logger.exception(
                    "✗ [Worker %d] Program %s failed: %s (total: %d successful, %d failed)",
                    worker_id,
                    row.aggregate_id,
                    e,
                    stats['successful'],
                    stats['failed']
                )

            finally:
                # Mark queue task as done
                queue.task_done()

        except asyncio.CancelledError:
            logger.info("Worker %d shutting down", worker_id)
            break
        except Exception as e:
            logger.exception("Worker %d error: %s", worker_id, e)
            await asyncio.sleep(1)  # Brief pause on error


async def claim_continuously(
    sb: Client,
    queue: asyncio.Queue,
    batch_size: int,
    poll_seconds: float,
    max_concurrent: int,
    stats: dict
) -> None:
    """Continuously claim programs from database and add to queue.

    Args:
        sb: Supabase client
        queue: Queue to put programs into
        batch_size: Number of programs to claim per batch
        poll_seconds: Seconds to sleep when no work available
        max_concurrent: Maximum concurrent programs (for calculating capacity)
        stats: Shared dict for statistics tracking
    """
    consecutive_empty = 0

    while True:
        try:
            # Check if queue has space for a full batch
            # Only claim if we have significant capacity available
            queue_space = queue.maxsize - queue.qsize()

            if queue_space < batch_size:
                # Queue nearly full, wait before claiming more
                if consecutive_empty == 0:
                    logger.info(
                        "Queue nearly full (%d/%d), waiting before claiming more...",
                        queue.qsize(),
                        queue.maxsize
                    )
                    consecutive_empty = -1  # Mark as waiting due to full queue
                await asyncio.sleep(poll_seconds)
                continue

            # Claim a batch of programs
            rows = await asyncio.to_thread(claim_batch, sb, batch_size)

            if not rows:
                consecutive_empty += 1
                if consecutive_empty == 1:
                    logger.info("No programs available, waiting %ss...", poll_seconds)
                elif consecutive_empty % 10 == 0:  # Log every 10th empty poll
                    logger.info("Still waiting for programs (empty polls: %d)...", consecutive_empty)

                await asyncio.sleep(poll_seconds)
                continue

            # Reset empty counter
            if consecutive_empty != 0:
                if consecutive_empty > 0:
                    logger.info("Programs available again after %d empty polls", consecutive_empty)
                else:
                    logger.info("Queue has space, resuming claims")
                consecutive_empty = 0

            # Add all claimed programs to queue
            stats['claimed'] += len(rows)

            # Calculate approximate programs in processing
            # claimed - (successful + failed) - queue_size = in processing
            in_processing = stats['claimed'] - stats['successful'] - stats['failed'] - queue.qsize()
            in_processing = max(0, min(in_processing, max_concurrent))  # Clamp to 0-max_concurrent

            logger.info(
                "Claimed %d programs (total claimed: %d, queue: %d/%d, in processing: ~%d)",
                len(rows),
                stats['claimed'],
                queue.qsize(),
                queue.maxsize,
                in_processing
            )

            for row in rows:
                await queue.put(row)  # Should not block since we checked space above

        except asyncio.CancelledError:
            logger.info("Claim producer shutting down")
            break
        except Exception as e:
            logger.exception("Error in claim producer: %s", e)
            await asyncio.sleep(max(1.0, poll_seconds))


async def main_async() -> None:
    """Async main loop for continuous processing with producer-consumer pattern."""
    # Import settings from main app
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    app_root = os.path.abspath(os.path.join(root, ".."))
    if app_root not in sys.path:
        sys.path.insert(0, app_root)

    from src.config import get_settings  # type: ignore
    settings = get_settings()

    # Configure logging using centralized settings
    logging.basicConfig(level=settings.log_level)

    url = settings.get_supabase_url_for_container()
    logger.info("Using SUPABASE_URL=%s", url)
    wait_for_supabase(url, settings.supabase_wait_timeout)
    sb = init_supabase(settings)
    poll_seconds = settings.outbox_poll_interval
    batch_size = settings.outbox_batch_size
    max_concurrent = settings.outbox_max_concurrent
    formalization_timeout = settings.outbox_formalization_timeout

    logger.info(
        "Starting formalizer outbox worker with worker pool architecture; "
        "poll=%ss batch=%s workers=%s timeout=%ss",
        poll_seconds,
        batch_size,
        max_concurrent,
        formalization_timeout
    )

    # Create queue for producer-consumer pattern
    # Queue size = 2x concurrency to allow buffering without unbounded growth
    queue = asyncio.Queue(maxsize=max_concurrent * 2)

    # Shared statistics dict
    stats = {
        'claimed': 0,
        'successful': 0,
        'failed': 0,
        'timeouts': 0,
        'total_time': 0.0
    }

    # Log statistics periodically
    async def log_stats_periodically():
        """Log statistics every 60 seconds."""
        while True:
            try:
                await asyncio.sleep(60)
                if stats['successful'] + stats['failed'] > 0:
                    avg_time = stats['total_time'] / stats['successful'] if stats['successful'] > 0 else 0
                    logger.info(
                        "📊 Statistics: claimed=%d, successful=%d, failed=%d (timeouts=%d), "
                        "avg_time=%.2fs, queue_size=%d",
                        stats['claimed'],
                        stats['successful'],
                        stats['failed'],
                        stats['timeouts'],
                        avg_time,
                        queue.qsize()
                    )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Error logging stats: %s", e)

    # Create fixed pool of worker tasks
    # Each worker loops forever, processing one program at a time
    # This naturally limits concurrency without needing a semaphore
    workers = [
        worker_task(i, sb, queue, formalization_timeout, stats)
        for i in range(max_concurrent)
    ]

    # Run producer and worker pool concurrently
    try:
        await asyncio.gather(
            claim_continuously(sb, queue, batch_size, poll_seconds, max_concurrent, stats),
            *workers,
            log_stats_periodically(),
        )
    except KeyboardInterrupt:
        logger.info("Received interrupt, shutting down gracefully...")
    except Exception:
        logger.exception("Fatal error in main loop")
        raise


def main() -> None:
    """Entry point that runs the async main loop."""
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
