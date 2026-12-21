"""Baseline/reset freshness tracking over all live programs (see docs/freshness-detection.md).

Two modes:

* ``--reset-only`` (recommended for scheduled/batch runs) — **clears** all prior per-source
  freshness for the dataset (a true clean slate) and returns immediately. The always-on
  freshness-worker then re-anchors every cleared program on its next sweeps — including SGAI
  for JS-only sources. This keeps the run fast (a few DB writes) and NON-BLOCKING: the
  slow per-source re-fetch happens in the background worker, not in this process.

* default (no flag) — reset, then run the full per-source pipeline here, serially, for every
  program (incl. inline SGAI), resolving everything up front. Correct but slow; it holds the
  process for the whole pass, so prefer ``--reset-only`` for scheduled runs.

Both are idempotent and re-runnable. The reset keeps each source's ``ignore_rules`` (curator
„harmless" marks are curation, not freshness). Run via:

    docker compose -f docker-compose.freshness-worker.yaml run --rm \
        freshness-worker python -m src.freshness.baseline --reset-only
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List

from src.freshness.worker import (
    _CONCURRENCY,
    _DATASET,
    _PROG_FIELDS,
    init_supabase,
    process_programs,
)

logger = logging.getLogger(__name__)


def _all_programs(sb) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    page = 1000
    start = 0
    while True:
        rows = (
            sb.table("funding_programs").select(_PROG_FIELDS)
            .eq("dataset", _DATASET).range(start, start + page - 1).execute().data or []
        )
        out.extend(rows)
        if len(rows) < page:
            break
        start += page
    return out


# Everything freshness-state (re-derived by the sweep), but NOT ignore_rules / url — those
# are curation and must survive a re-baseline (the curator marked them once). Nor the audit trails
# (adopted_log / rescrape_log / triage_* / content_snapshots) — those are history, kept for revert.
# `unreachable_since` IS cleared: a clean slate restarts the offline clock, so a re-baseline can't
# immediately make a long-offline source removable (the rescraper's 30-day threshold re-accrues).
_CLEAR_SOURCE = {
    "anchor_sig": None, "anchor_at": None, "anchor_content": None,
    "last_sig": None, "last_content": None, "last_success_at": None,
    "history": [], "status": None, "method": None, "unreachable_since": None,
    "check_mode": "free", "sgai_checked_at": None, "sgai_failures": 0,
}


def reset_dataset_freshness(sb, program_ids: List[str], chunk: int = 200) -> None:
    """Clean slate before re-baselining: clear per-source freshness state (KEEPING each
    source's `ignore_rules` — curator „harmless" marks are curation, not freshness) and null
    the program-level columns, so un-reached programs read as „Ausstehend" until the sweep
    reaches them. Stale rows (removed references) are pruned per program by the sweep."""
    for i in range(0, len(program_ids), chunk):
        batch = program_ids[i:i + chunk]
        sb.table("program_source_freshness").update(_CLEAR_SOURCE).in_("program_id", batch).execute()
    sb.table("funding_programs").update({
        "is_obsolete": False, "source_check_status": None,
        "source_changed_at": None, "source_checked_at": None,
        "rescrape_checked_at": None,  # reset the offline-repair cooldown → re-evaluate fresh
    }).eq("dataset", _DATASET).execute()


def main() -> None:
    import argparse

    from src.config import get_settings

    parser = argparse.ArgumentParser(description="Baseline/reset freshness for the dataset.")
    parser.add_argument(
        "--reset-only",
        action="store_true",
        help="Only clear per-source freshness state (fast, DB-only) and let the always-on "
        "freshness-worker re-anchor programs on its next sweeps (incl. SGAI for JS pages). "
        "Non-blocking — use this from CI. Without it, the reset is followed by a full serial "
        "re-anchor pass here (slow; holds the runner).",
    )
    args = parser.parse_args()

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    sb = init_supabase(settings)
    progs = _all_programs(sb)
    logger.info("Resetting freshness for dataset=%s (%d program(s))", _DATASET, len(progs))
    reset_dataset_freshness(sb, [p["id"] for p in progs])

    if args.reset_only:
        logger.info(
            "Reset-only: cleared freshness for %d program(s). The freshness-worker re-anchors "
            "them on its next sweeps (incl. SGAI for JS pages) — nothing more to do here.",
            len(progs),
        )
        return

    logger.info("Baselining %d program(s) in dataset=%s (concurrency=%d)", len(progs), _DATASET, _CONCURRENCY)
    t0 = time.monotonic()
    executor = ThreadPoolExecutor(max_workers=_CONCURRENCY, thread_name_prefix="baseline")
    try:
        # per-program failures are isolated + logged inside process_programs
        process_programs(settings, progs, True, executor)
    finally:
        executor.shutdown(wait=True)
    logger.info("Baseline complete: %d program(s) in %.0fs", len(progs), time.monotonic() - t0)


if __name__ == "__main__":
    main()
