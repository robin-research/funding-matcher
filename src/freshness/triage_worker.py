"""Resident outbox worker: runs the change-triage agent per-program, as programs go obsolete.

The freshness worker enqueues a `program_triage_outbox` event whenever a program is obsolete (see
docs/change-triage-agent.md). This worker drains that queue and runs the SAME judging/apply
logic as the manual batch runner (`change_triage.run.triage_program`) — which skips precisely via
`triage_sig` when a program's diff hasn't changed since last judged, so a re-enqueued still-obsolete
program is a cheap no-op (no LLM). Mirrors the outbox-codegen/tagger/vectorstore worker shape but
needs no sandbox/runner pool — just the app code + OPENROUTER_API_KEY.

Run: `python -m src.freshness.triage_worker` (in the robin-matcher image).
"""

from __future__ import annotations

import datetime
import logging
import time
from typing import Any, Dict, List, Optional

import httpx
from supabase import Client, create_client

logger = logging.getLogger("triage_worker")

_POLL_S = 10.0            # set from env in main()
_BATCH = 5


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
    return sb.rpc("claim_program_triage_outbox", {"p_limit": limit}).execute().data or []


def mark_processed(sb: Client, ids: List[str]) -> None:
    if not ids:
        return
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    sb.table("program_triage_outbox").update({"processed_at": now}).in_("id", ids).execute()


def mark_error(sb: Client, event_id: str, error: str) -> None:
    # keep the row claimable again (unclaim) so it retries until p_max_attempts.
    sb.table("program_triage_outbox").update({"error": error[:1000], "claimed_at": None}) \
        .eq("id", event_id).execute()


def _fetch_program(sb: Client, pid: str) -> Optional[Dict[str, Any]]:
    rows = (
        sb.table("funding_programs").select("id,name,organization,description")
        .eq("id", pid).limit(1).execute().data or []
    )
    return rows[0] if rows else None


def process_row(sb: Client, row: Dict[str, Any]) -> None:
    """Triage one enqueued program (reuses the batch runner's per-program logic)."""
    from src.assistants.change_triage.run import triage_program

    pid = row.get("aggregate_id")
    prog = _fetch_program(sb, pid)
    if prog is None:  # deleted between enqueue and now → nothing to do
        logger.info("triage: program %s no longer exists — skipping", pid)
        return
    today = datetime.date.today().isoformat()
    stats = triage_program(prog, today, dry_run=False)
    logger.info("triage program=%s (%s): %s", pid, prog.get("name") or "", stats)


def drain_once(sb: Client, limit: int) -> Dict[str, int]:
    """Claim one batch, triage each program, mark results. Returns per-batch counters. A bad
    program is marked error (retried until p_max_attempts) and never wedges the rest of the batch."""
    rows = claim_batch(sb, limit)
    done: List[str] = []
    errored = 0
    for row in rows:
        try:
            process_row(sb, row)
            done.append(row["id"])
        except Exception as err:  # noqa: BLE001 - one bad program must not wedge the batch
            errored += 1
            logger.exception("triage failed for event %s (program=%s): %s",
                             row.get("id"), row.get("aggregate_id"), err)
            mark_error(sb, row["id"], str(err))
    mark_processed(sb, done)
    return {"claimed": len(rows), "processed": len(done), "errored": errored}


def run() -> None:
    sb = init_supabase()
    from src.config import get_settings

    wait_for_supabase(get_settings().get_supabase_url_for_container())
    logger.info("triage worker started (poll=%.1fs batch=%d)", _POLL_S, _BATCH)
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
    _POLL_S = float(os.environ.get("TRIAGE_POLL_S", "10"))
    _BATCH = int(os.environ.get("TRIAGE_BATCH_SIZE", "5"))
    run()


if __name__ == "__main__":
    main()
