"""SGAI rendering for JS-only sources (see docs/freshness-detection.md).

Called **inline** by the worker's per-source pipeline (`worker._check_source`): when a basic
check comes back „Nur mit JavaScript lesbar", the source is rendered here in the same pass.
SGAI runs the JavaScript and returns Markdown, which we hash into the **same** history /
`classify()` / diff pipeline. The source then rides the **'sgai' track** (re-rendered on its
own cadence; the free HTTP check is skipped for it). After N failed renders it becomes
**'manual'** (human-only) so we never pay indefinitely. Uses SGAI `scrape` (1 credit), never
`extract`. Off unless FRESHNESS_SGAI_ENABLED=1 (on by default).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from src.freshness import worker as w

logger = logging.getLogger(__name__)


def _render(url: str):
    """SGAI-render `url` → ``(text, reason, hard)``. ``text`` is the normalized markdown or None on
    failure. ``hard`` distinguishes a GENUINE unrenderable page (rendered but too thin → counts
    toward the give-up budget) from a TRANSIENT error (API/network/rate-limit → must NOT retire a
    good page; retried next sweep)."""
    from src.assistants.scraper.sgai_client import scrape_markdown
    try:
        md = scrape_markdown(url)
    except Exception as err:  # noqa: BLE001 - one bad render shouldn't stop the sweep
        logger.warning("SGAI scrape failed for %s: %s", url, err)
        return None, "SGAI-Fehler", False  # transient (API/network/key/rate-limit) → don't count
    text = w.normalize_markdown(md or "")  # Markdown-safe: keeps literal '<'/'>' in text
    if len(text.encode("utf-8")) < w._JS_THIN_BYTES:
        return None, "SGAI: zu wenig Inhalt", True  # rendered but unusable (wall/stub) → hard failure
    return text, "", False


def _recently_rendered(sb, pid: str, url: str, now: str) -> Optional[str]:
    """If this source was SGAI-checked within the debounce window (a baseline/worker race
    already rendered it), return its stored status so we can skip a duplicate paid render."""
    fresh = (
        sb.table("program_source_freshness").select("sgai_checked_at,status")
        .eq("program_id", pid).eq("url", url).limit(1).execute().data or []
    )
    at = fresh[0].get("sgai_checked_at") if fresh else None
    if at and w._age_seconds(now, at) < w._MIN_RECHECK_GAP_S:
        return w._COL_STATUS.get(fresh[0].get("status"), "ok")
    return None


def render_and_store(sb, pid: str, url: str, row: Optional[Dict[str, Any]], now: str) -> str:
    """Render one source with SGAI and upsert its freshness row; return its classify status.
    Feeds the same history/classify pipeline as the HTTP path (method='sgai')."""
    skip = _recently_rendered(sb, pid, url, now)  # don't pay twice on a race / rapid re-run
    if skip is not None:
        return skip
    row = row or {}
    hist = row.get("history") or []
    anchor_sig = row.get("anchor_sig")
    with w._sgai_gate:  # cap concurrent SGAI renders across pool threads (account rate limit)
        text, reason, hard = _render(url)
    fields: Dict[str, Any] = {
        "program_id": pid, "url": url, "source_type": "html",
        "sgai_checked_at": now, "updated_at": now,
    }
    if text is None:
        prev = int(row.get("sgai_failures") or 0)
        if hard:  # genuinely unrenderable → count toward give-up; retire to 'manual' at the cap
            failures = prev + 1
            mode = "manual" if failures >= w._SGAI_MAX_FAILURES else "sgai"
            if failures >= w._SGAI_MAX_FAILURES:
                logger.info("SGAI gave up on %s after %d hard failures → manual", url, failures)
        else:  # transient error → keep the budget AND the current track (retry next sweep)
            failures = prev
            mode = row.get("check_mode") or "sgai"
        entry = {"at": now, "sig": w._UNVERIFIABLE, "reason": reason}
        fields.update({
            "history": (hist + [entry])[-w._HISTORY_N:],
            "sgai_failures": failures,
            "status": w._STATUS_COL["unverifiable"],
            "check_mode": mode,
        })
        status = "unverifiable"
    else:
        token = w._content_sig(text, row.get("ignore_rules") or [])
        entry = {"at": now, "sig": token}
        # (Re-)anchor when the content REPRESENTATION becomes Markdown — i.e. the first SGAI
        # render, or a switch from an HTML anchor (method != 'sgai'). An HTML-text anchor can
        # never equal a Markdown-text hash, so comparing across representations would falsely
        # read „changed"; start the history fresh for the new representation.
        if anchor_sig is None or row.get("method") != "sgai":
            anchor_sig = token
            new_hist = [entry]
            fields.update({"anchor_sig": token, "anchor_at": now, "anchor_content": text})
        else:
            new_hist = (hist + [entry])[-w._HISTORY_N:]
        status = w.classify(anchor_sig, new_hist)
        fields.update({
            "history": new_hist, "last_sig": token, "last_content": text, "last_success_at": now,
            "status": w._STATUS_COL[status], "method": "sgai", "check_mode": "sgai",
            "sgai_failures": 0,
        })
        logger.info("SGAI rendered %s (%d B) → %s", url, len(text.encode("utf-8")), status)
    sb.table("program_source_freshness").upsert(fields, on_conflict="program_id,url").execute()
    return status
