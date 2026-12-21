"""Clear ALL freshness suppression rules for a dataset (dev / agent evaluation).

Deletes every ignore rule (agent + curator) and the change-triage agent's triage state
(triage_dismissed / triage_sig / triage_keep_notes), resurfacing every suppressed diff so the
agent can be re-evaluated from scratch. Keeps stored content — diffs recompute, nothing is lost —
and does NOT undo any Übernehmen (adopts are baked into the anchor). Irreversible for curator-made
rules, so this is a development tool. Pair it with the change-triage reannotate job.

    uv run python -m src.freshness.clear_rules --dataset default --dry-run   # count only
    uv run python -m src.freshness.clear_rules --dataset default             # clear
"""

from __future__ import annotations

import argparse
import logging

from dotenv import load_dotenv

from src.ingestion import repo

load_dotenv(override=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("clear_rules")


def main() -> None:
    parser = argparse.ArgumentParser(description="Clear all freshness suppression rules for a dataset.")
    parser.add_argument("--dataset", default="default", help="Dataset to clear (default: default).")
    parser.add_argument("--dry-run", action="store_true", help="Count what would be cleared; write nothing.")
    parser.add_argument(
        "--clear-revisions", action="store_true",
        help="ALSO wipe the Änderungsverlauf (funding_program_revisions). Off by default: the "
             "revision history is an audit trail, not agent state. Each program is re-based on "
             "its current description afterwards so diffs keep working.",
    )
    args = parser.parse_args()

    res = repo.clear_suppression_rules(
        args.dataset, dry_run=args.dry_run, clear_revisions=args.clear_revisions
    )
    logger.info(
        "%s %d rule(s) across %d source(s) in %d program(s) (dataset=%s). "
        "Änderungsverlauf: %s.%s",
        "Would clear" if args.dry_run else "Cleared",
        res["rules"], res["sources"], res["programs"], args.dataset,
        (f"{res['revisions']} revision(s) wiped, {res['baselines']} baseline(s) re-written"
         if args.clear_revisions else "kept (pass --clear-revisions to wipe)"),
        "" if args.dry_run else " Re-run change-triage (reannotate) to re-evaluate the agents.",
    )


if __name__ == "__main__":
    main()
