"""Resident outbox worker: runs the rescraper agent per program, as the change-triage agent keeps
meaningful changes (see docs/rescraper.md).

The change-triage runner enqueues a `program_rescrape_outbox` event whenever it keeps a hunk. This
worker drains that queue and runs the SAME per-program logic as the manual runner
(`rescraper.run.rescrape_program`), which is idempotent and fault-tolerant:

* optimistic concurrency — if the source moved since the agent judged it, `apply_rescrape` raises
  `RescrapeConflict`; the event is marked-error (unclaimed) and retried until p_max_attempts.
* a program with no changed sources (already resolved between enqueue and now) is a cheap no-op.

Mirrors the outbox-triage worker shape — just app code + OPENROUTER_API_KEY (+ SGAI_API_KEY for the
fetch fallback). Run: `python -m src.freshness.rescrape_worker`.
"""

from __future__ import annotations

import datetime
import logging
import time
from typing import Any, Dict, List

import httpx
from supabase import Client, create_client

logger = logging.getLogger("rescrape_worker")

_POLL_S = 15.0            # set from env in main()
_BATCH = 3


def init_supabase() -> Client:
    from src.config import get_settings

    s = get_settings()
    return create_client(s.get_supabase_url_for_container(), s.supabase_service_role_key)


def wait_for_supabase(url: str, timeout_seconds: float = 60.0) -> None:
    deadline = time.time() + timeout_seconds
    probe = url.rstrip("/") + "/"
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        try:
            with httpx.Client(timeout=httpx.Timeout(3.0, connect=3.0)) as c:
                if c.get(probe).status_code < 500:
                    logger.info("Supabase reachable at %s (attempt %d)", url, attempt)
                    return
        except Exception:  # noqa: BLE001
            pass
        time.sleep(min(1.0 * attempt, 5.0))
    logger.warning("Supabase not reachable after %.1fs at %s", timeout_seconds, url)


def claim_batch(sb: Client, limit: int) -> List[Dict[str, Any]]:
    return sb.rpc("claim_program_rescrape_outbox", {"p_limit": limit}).execute().data or []


def mark_processed(sb: Client, ids: List[str]) -> None:
    if not ids:
        return
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    sb.table("program_rescrape_outbox").update({"processed_at": now}).in_("id", ids).execute()


def mark_error(sb: Client, event_id: str, error: str) -> None:
    # keep the row claimable again (unclaim) so it retries until p_max_attempts.
    sb.table("program_rescrape_outbox").update({"error": error[:1000], "claimed_at": None}) \
        .eq("id", event_id).execute()


def process_row(row: Dict[str, Any]) -> None:
    """Rescrape one enqueued program (reuses the runner's per-program logic)."""
    from src.assistants.rescraper.run import rescrape_program

    pid = row.get("aggregate_id")
    out = rescrape_program(str(pid), dry_run=False)
    logger.info("rescrape program=%s: %s", pid, {k: out.get(k) for k in ("outcome", "reason")})


def drain_once(sb: Client, limit: int) -> Dict[str, int]:
    """Claim one batch, rescrape each program, mark results. A bad program is marked error (retried
    until p_max_attempts) and never wedges the rest of the batch."""
    rows = claim_batch(sb, limit)
    done: List[str] = []
    errored = 0
    for row in rows:
        try:
            process_row(row)
            done.append(row["id"])
        except Exception as err:  # noqa: BLE001 - one bad program must not wedge the batch
            errored += 1
            logger.exception("rescrape failed for event %s (program=%s): %s",
                             row.get("id"), row.get("aggregate_id"), err)
            mark_error(sb, row["id"], str(err))
    mark_processed(sb, done)
    return {"claimed": len(rows), "processed": len(done), "errored": errored}


def run() -> None:
    sb = init_supabase()
    from src.config import get_settings

    wait_for_supabase(get_settings().get_supabase_url_for_container())
    logger.info("rescrape worker started (poll=%.1fs batch=%d)", _POLL_S, _BATCH)
    while True:
        try:
            n = drain_once(sb, _BATCH)["claimed"]
        except Exception as err:  # noqa: BLE001 - transient DB/network → back off and retry
            logger.warning("drain failed: %s", err)
            n = 0
        if not n:
            time.sleep(_POLL_S)


def main() -> None:
    import os

    global _POLL_S, _BATCH
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    _POLL_S = float(os.environ.get("RESCRAPE_POLL_S", "15"))
    _BATCH = int(os.environ.get("RESCRAPE_BATCH_SIZE", "3"))
    run()


if __name__ == "__main__":
    main()
