"""Give every program in a dataset a baseline revision if its „Änderungsverlauf" is empty.

`list_revisions` diffs each revision against the PREVIOUS stored one, so a program with no
history renders its first change as plain text (no green/red diff) and offers no
„Beschreibung zurücksetzen". The write paths (promote, seed, clear-rules) each lay this floor
themselves; this script is the idempotent backstop — run it as the LAST step of any job that
creates programs or empties their history, and the invariant cannot be left broken.

    uv run python -m scripts.ensure_revision_baselines --dataset primary --dry-run
    uv run python -m scripts.ensure_revision_baselines --dataset primary
"""

from __future__ import annotations

import argparse
import logging
import sys

from dotenv import load_dotenv

from src.ingestion import repo

load_dotenv(override=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("ensure_baselines")


def main() -> None:
    ap = argparse.ArgumentParser(description="Backfill missing baseline revisions for a dataset.")
    ap.add_argument("--dataset", required=True, help="Dataset to check (e.g. primary).")
    ap.add_argument("--dry-run", action="store_true", help="Count what is missing; write nothing.")
    args = ap.parse_args()

    res = repo.ensure_baseline_revisions(args.dataset, dry_run=args.dry_run)
    logger.info(
        "%s %d baseline revision(s) for %d program(s) in dataset=%s.",
        "Would write" if args.dry_run else "Wrote", res["written"], res["programs"], args.dataset,
    )
    if res["programs"] == 0:
        logger.error("No programs found for dataset=%s — wrong dataset name?", args.dataset)
        sys.exit(1)


if __name__ == "__main__":
    main()
