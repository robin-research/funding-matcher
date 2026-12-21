"""Re-enqueue funding_programs whose tags are stale (or missing) for re-tagging.

When the GLiNER tagger's SCHEMA_VERSION is bumped, existing rows in
funding_programs carry an older tags_schema_version. This script scans for
those rows and inserts an event into program_tagging_outbox for each so the
outbox-tagger worker re-processes them.

Usage:
    uv run python scripts/reenqueue_stale_tags.py            # enqueue
    uv run python scripts/reenqueue_stale_tags.py --dry-run  # report only

Reads SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY from the environment (e.g. `uv run --env-file .env`).
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from supabase import create_client

# Import the current schema version from the worker package, so this script is
# always in lockstep with what the worker would write.
sys.path.insert(0, "outbox-tagger")
from outbox_worker.funding_extraction.config import SCHEMA_VERSION  # noqa: E402


def _fetch_stale(sb, target_version: str) -> list[dict[str, Any]]:
    """Return funding_programs rows whose tags_schema_version is missing or != target."""
    fields = "id,name,url,description,dataset,tags_schema_version"
    rows: list[dict[str, Any]] = []
    page = 1000
    start = 0
    while True:
        resp = (
            sb.table("funding_programs")
            .select(fields)
            .range(start, start + page - 1)
            .execute()
        )
        batch = getattr(resp, "data", None) or []
        if not batch:
            break
        for r in batch:
            v = r.get("tags_schema_version")
            if v != target_version:
                rows.append(r)
        if len(batch) < page:
            break
        start += page
    return rows


def _enqueue(sb, rows: list[dict[str, Any]]) -> int:
    """Insert one event per row into program_tagging_outbox."""
    payloads = [
        {
            "aggregate_id": r["id"],
            "event_type": "update",
            "payload": {
                "id": r["id"],
                "name": r.get("name"),
                "url": r.get("url"),
                "description": r.get("description"),
                "dataset": r.get("dataset"),
            },
        }
        for r in rows
    ]
    if not payloads:
        return 0
    # Supabase python client handles chunked inserts internally, but cap at 500
    # per insert to keep payloads sane.
    inserted = 0
    CHUNK = 500
    for i in range(0, len(payloads), CHUNK):
        sb.table("program_tagging_outbox").insert(payloads[i:i + CHUNK]).execute()
        inserted += len(payloads[i:i + CHUNK])
    return inserted


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Report stale rows without enqueuing")
    args = parser.parse_args()

    from src.config import get_settings  # type: ignore

    settings = get_settings()
    sb = create_client(settings.supabase_url, settings.supabase_service_role_key)

    target = SCHEMA_VERSION
    stale = _fetch_stale(sb, target)
    print(f"target_schema_version={target}")
    print(f"stale_rows={len(stale)}")

    if args.dry_run:
        for r in stale[:20]:
            print(f"  {r['id']}  version={r.get('tags_schema_version')!r}  url={r.get('url')}")
        if len(stale) > 20:
            print(f"  … and {len(stale) - 20} more")
        return

    n = _enqueue(sb, stale)
    print(f"enqueued={n}")


if __name__ == "__main__":
    main()
