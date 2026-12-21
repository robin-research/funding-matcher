"""Runner for the change-triage agent (see docs/change-triage-agent.md).

Selects obsolete (Veraltet) programs — the ones the freshness sweep skips — and, for each
changed HTML source, asks the agent to judge the diff per hunk (keep / adopt / ignore, using a
per-hunk VERLAUF of past values). „ignore“ hunks become context-anchored ignore rules and „adopt“
hunks are re-baselined into the anchor (both via the same repo path a curator uses); „keep“ is left
Veraltet for a human. A source whose diff hasn't changed since it was last judged (``triage_sig``)
is skipped, so re-runs don't re-burn tokens.

Requires ``OPENROUTER_API_KEY`` (or ``OPENAI_API_KEY``) plus the Supabase env the repo uses.

Examples
--------
    # triage up to 50 obsolete programs and apply rules
    uv run python -m src.assistants.change_triage.run --limit 50

    # inspect the agent's verdicts without writing anything
    uv run python -m src.assistants.change_triage.run --limit 20 --dry-run
"""

from __future__ import annotations

import argparse
import datetime
import logging
from typing import Any, Dict, List

from dotenv import load_dotenv

from src.assistants.change_triage.agent import triage_source
from src.freshness.diff import hunk_key, region_trail, split_hunks
from src.freshness.worker import _sha16
from src.ingestion import repo

load_dotenv(override=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("change_triage")


def _diff_sig(diff: List[str]) -> str:
    return _sha16("\n".join(diff))


def triage_program(program: Dict[str, Any], today: str, dry_run: bool, force: bool = False) -> Dict[str, int]:
    """Triage every changed source of one program. Returns per-program counters."""
    pid = program["id"]
    # decided = what the model chose (post-downgrade); applied = what apply_triage actually wrote
    # (rules added + hunks spliced) — they can differ if the page changed mid-run or a hunk was
    # un-anchorable, so we report both to keep the summary honest.
    stats = {"sources": 0, "skipped": 0, "ignored": 0, "adopted": 0, "kept": 0,
             "rules_added": 0, "adopts_applied": 0}
    for source in repo.list_source_freshness(pid):
        diff = source.get("diff") or []
        if source.get("verdict") != "changed" or not diff:
            continue  # PDFs (no line diff) and unchanged sources are always left for a human
        sig = _diff_sig(diff)
        if not force and source.get("triage_sig") == sig:
            stats["skipped"] += 1
            continue
        hunks = split_hunks(diff)
        if not hunks:
            continue
        stats["sources"] += 1
        # per-hunk trail: what this same spot read at previous checks (recurring signal)
        snaps = source.get("content_snapshots") or []
        trails = {i: t for i in range(len(hunks)) if (t := region_trail(hunks[i], snaps))}
        verdicts = triage_source(program, source, hunks, today, trails=trails)
        ignores: List[Dict[str, Any]] = []
        adopts: List[Dict[str, Any]] = []
        keep_notes: Dict[str, str] = {}
        keep_titles: Dict[str, str] = {}
        for v in verdicts:
            if not (0 <= v.index < len(hunks)):
                continue
            hunk = hunks[v.index]
            decision = v.decision  # trust the model's three-way decision as-is
            stats["ignored" if decision == "ignore" else "adopted" if decision == "adopt" else "kept"] += 1
            # Attach note + title to the hunk for EVERY verdict (keyed by content). On a hunk that
            # stays visible they surface as its label + „KI-Einschätzung"; on a suppressed one they
            # are simply unused.
            k = hunk_key(hunk)
            if v.note:
                keep_notes[k] = v.note
            if v.title:
                keep_titles[k] = v.title
            item = {"hunk": hunk, "title": v.title, "category": v.category, "note": v.note}
            if decision == "ignore":
                ignores.append(item)
                logger.info("  IGNORE hunk %d [%s] %s — %s", v.index, v.category or "?", v.title or "", v.note)
            elif decision == "adopt":
                adopts.append(item)
                logger.info("  adopt  hunk %d [%s] %s — %s", v.index, v.category or "?", v.title or "", v.note)
            else:
                logger.info("  keep   hunk %d: %s — %s", v.index, v.title or "", v.note)
        if not dry_run:
            res = repo.apply_triage(pid, source["url"], ignores, adopts, keep_notes, keep_titles, sig)
            stats["rules_added"] += res["added"]
            stats["adopts_applied"] += res["adopted"]
            decided = len(ignores) + len(adopts)
            if res["added"] + res["adopted"] < decided:
                logger.warning("  %s: decided %d ignore/adopt but applied only %d rule(s)+%d adopt(s) "
                               "(page changed mid-run? will re-judge next run)",
                               source["url"], decided, res["added"], res["adopted"])
            logger.info("  applied %d rule(s) + %d adopt(s) to %s", res["added"], res["adopted"], source["url"])
    # A kept hunk is a MEANINGFUL change → hand the program to the rescraper (event-driven, deduped
    # to at most one pending job). Skipped on dry-run; a failed enqueue never sinks the triage run.
    if stats["kept"] > 0 and not dry_run:
        try:
            repo.enqueue_rescrape(pid)
        except Exception as err:  # noqa: BLE001 - enqueue is best-effort; the CLI can re-run
            logger.warning("  enqueue_rescrape failed for %s: %s", pid, err)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the change-triage agent over obsolete programs.")
    parser.add_argument("--limit", type=int, default=100, help="Max obsolete programs to triage.")
    parser.add_argument("--dataset", default=None, help="Restrict to one dataset (default: all).")
    parser.add_argument("--dry-run", action="store_true", help="Print verdicts; write nothing.")
    parser.add_argument("--force", action="store_true",
                        help="Re-judge even sources whose diff was already triaged (ignore triage_sig).")
    args = parser.parse_args()

    programs = repo.list_triage_candidates(limit=args.limit, dataset=args.dataset)
    today = datetime.date.today().isoformat()
    logger.info("Triaging %d obsolete program(s)%s", len(programs), " (dry-run)" if args.dry_run else "")

    totals = {"programs": 0, "sources": 0, "skipped": 0, "ignored": 0, "adopted": 0, "kept": 0,
              "rules_added": 0, "adopts_applied": 0}
    for i, program in enumerate(programs, 1):
        logger.info("[%d/%d] %s", i, len(programs), program.get("name") or program["id"])
        try:
            s = triage_program(program, today, args.dry_run, args.force)
        except Exception as err:  # noqa: BLE001 - one bad program must not stop the batch
            logger.exception("program %s failed: %s", program["id"], err)
            continue
        totals["programs"] += 1
        for k in ("sources", "skipped", "ignored", "adopted", "kept", "rules_added", "adopts_applied"):
            totals[k] += s[k]

    logger.info(
        "Done: %d programs · %d sources · %d skipped | decided: %d ignore · %d adopt · %d keep | "
        "applied: %d rule(s) · %d adopt(s)",
        totals["programs"], totals["sources"], totals["skipped"],
        totals["ignored"], totals["adopted"], totals["kept"],
        totals["rules_added"], totals["adopts_applied"],
    )


if __name__ == "__main__":
    main()
