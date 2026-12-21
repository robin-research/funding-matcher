from typing import Dict, List, Optional

from langgraph.graph import MessagesState

from src.assistants.scraper.schema import EmitPrograms


class ScraperState(MessagesState):
    """Graph state for one scrape job (one funding program, seeded by its URLs).

    Inherits ``messages`` (the running tool conversation) from MessagesState. The
    input fields are set by the caller in the initial state; ``agent_response`` holds
    the validated terminal answer once ``EmitPrograms`` has been called.
    """

    provided_urls: List[Dict[str, str]]  # [{url, comment}, ...] — the input seeds
    program_hint: str  # the program's expected name, if the caller knows it (see graph)
    dataset: str  # routing key carried through to the DB row
    tier: str  # budget tier: sparsam | standard | gruendlich (selects budget + model)
    extracted_at: str  # ISO date the caller stamps the job with
    url_repairs: int  # how many dead-URL repair rounds have run (bounds the loop)
    agent_response: Optional[EmitPrograms]  # the final list[ScrapedProgram], wrapped
