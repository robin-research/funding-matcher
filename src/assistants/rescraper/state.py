from typing import Any, Dict, List, Optional

from langgraph.graph import MessagesState

from src.assistants.rescraper.schema import EmitRescrape


class RescraperState(MessagesState):
    """Graph state for one rescrape (one program, all its changed sources at once).

    Inherits ``messages`` from MessagesState. The input fields are set by the caller (worker /
    runner) from the freshness data already on hand; ``agent_response`` holds the validated
    ``EmitRescrape`` once the terminal tool is called.
    """

    program_id: str
    name: str
    organization: str
    dataset: str
    tier: str                      # budget tier (sparsam | standard | gruendlich); default standard
    existing_description: str      # the curated, currently-served description to edit
    sources: List[Dict[str, Any]]  # per changed source: {url, source_type, diff, keep_titles,
    #                                keep_notes, last_content} — see repo.gather_rescrape_context
    all_sources: List[Dict[str, Any]]  # every active reference + reachability (url, source_type,
    #                                    status, reachable, unreachable_since) — for add/replace/remove
    today: str                     # ISO date
    agent_response: Optional[EmitRescrape]
