"""Standalone runner for the rescraper agent (see docs/rescraper.md).

Given a program id: gather its changed-source context (diff + triage keep-notes + new source text),
run the LangGraph agent, and either print the decision (``--dry-run``, for prompt tuning) or apply
it via ``repo.apply_rescrape``. The resident worker (``src.freshness.rescrape_worker``) calls the
same ``rescrape_program`` per enqueued event.

Requires ``OPENROUTER_API_KEY`` (+ ``SGAI_API_KEY`` for the fetch fallback) and the Supabase env.

Examples
--------
    # inspect the decision + proposed description, write nothing
    uv run python -m src.assistants.rescraper.run <program_id> --dry-run

    # apply
    uv run python -m src.assistants.rescraper.run <program_id>
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from src.assistants.rescraper.graph import graph
from src.ingestion import repo

load_dotenv(override=True)

logger = logging.getLogger("rescraper")


def rescrape_program(program_id: str, dry_run: bool = False, tier: Optional[str] = None) -> Dict[str, Any]:
    """Rescrape ONE program: gather context → run the agent → apply (or, dry-run, just report)."""
    ctx = repo.gather_rescrape_context(program_id)
    # Run when there's a content change (triage-keep path) OR an unreachable source (offline-repair
    # path). Skip only when neither — nothing for the agent to do.
    unreachable = [s for s in (ctx.get("all_sources") or []) if s.get("reachable") is False]
    if not ctx["sources"] and not unreachable:
        return {"outcome": "skip", "reason": "nothing pending"}

    prog = ctx["program"]
    state = {
        "messages": [],
        "program_id": prog["id"],
        "name": prog.get("name") or "",
        "organization": prog.get("organization") or "",
        "dataset": prog.get("dataset") or "",
        "tier": tier or "standard",
        "existing_description": prog.get("description") or "",
        "sources": ctx["sources"],
        "all_sources": ctx.get("all_sources") or [],
        "today": datetime.date.today().isoformat(),
    }
    result = graph.invoke(state, config={"recursion_limit": 30})
    emitted = result.get("agent_response")
    if emitted is None:
        return {"outcome": "error", "reason": "no EmitRescrape produced"}

    if dry_run:
        return {"outcome": emitted.outcome, "title": emitted.title, "notes": emitted.notes,
                "description": emitted.description,
                "add_sources": [s.model_dump() for s in emitted.add_sources],
                "replace_sources": [r.model_dump() for r in emitted.replace_sources],
                "remove_sources": emitted.remove_sources}

    res = repo.apply_rescrape(
        program_id, emitted.outcome, emitted.description, emitted.notes, title=emitted.title,
        add_sources=[s.model_dump() for s in emitted.add_sources],
        replace_sources=[r.model_dump() for r in emitted.replace_sources],
        remove_sources=list(emitted.remove_sources),
        base_sig=ctx["base_sig"],
    )
    return {**res, "title": emitted.title, "notes": emitted.notes}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    parser = argparse.ArgumentParser(description="Run the rescraper agent for one program.")
    parser.add_argument("program_id", help="The funding_programs.id to rescrape.")
    parser.add_argument("--dry-run", action="store_true", help="Print the decision; write nothing.")
    parser.add_argument("--tier", default=None, help="Budget tier (sparsam|standard|gruendlich).")
    args = parser.parse_args()

    out = rescrape_program(args.program_id, dry_run=args.dry_run, tier=args.tier)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
