"""Advisor session orchestration: create + stream sessions, continue them.

Composition contract (see `prompts.py` for details):
- The **SystemMessage** is stable per scenario — role, task structure,
  style, language rules. No project- or program-specific text.
- The **first HumanMessage** carries the actual instruction + all
  necessary context (raw project text, raw program description). This is
  the LLM's view of "the request".
- The UI displays a shorter, friendlier version of the request as the
  first user bubble (constructed client-side from the program name). The
  chat panel intentionally hides the verbose HumanMessage to keep the
  conversation readable; the model still reasons over the full context.

Yields normalized stream events that the router serializes to SSE.
"""

from __future__ import annotations

import logging
import uuid
from typing import AsyncIterator, List, Optional, TypedDict
from uuid import UUID

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langchain_core.runnables import RunnableConfig

from src.api.routers.attachments import AttachmentItem
from src.assistants.advisor.graph import advisor_graph
from src.assistants.advisor.prompts import (
    SYSTEM_PROMPT_BY_SCENARIO,
    render_attachments_block,
    render_llm_human_message,
)
from src.assistants.advisor.state import AdvisorScenario
from src.search.programs_repo import fetch_program_details_by_ids

logger = logging.getLogger(__name__)


class StreamEvent(TypedDict, total=False):
    type: str
    session_id: str
    text: str
    message: str


class AdvisorSessionError(Exception):
    """Raised when a session cannot be started (e.g. missing program)."""


async def _fetch_attached_programs(
    program_ids: Optional[List[UUID]],
) -> List[dict]:
    """Resolve @-mentioned program IDs to `{name, description}` records.

    Silently skips missing IDs and IDs whose description is empty — the
    attachments block needs a description to be useful, and an empty
    attachment would just confuse the model.
    """
    if not program_ids:
        return []
    fetched = await fetch_program_details_by_ids(program_ids)
    out: List[dict] = []
    for pid in program_ids:
        p = fetched.get(pid)
        if not p:
            logger.warning("advisor: attached program %s not found, skipping", pid)
            continue
        desc = (p.get("description") or "").strip()
        if not desc:
            logger.warning("advisor: attached program %s has no description, skipping", pid)
            continue
        out.append({"name": p.get("name") or "", "description": desc})
    return out


def _validate_context(
    scenario: AdvisorScenario,
    project_text: Optional[str],
    attached_programs: Optional[List[dict]] = None,
) -> None:
    if scenario == "clarify_fit":
        if not (project_text or "").strip():
            raise AdvisorSessionError("Klärungsanfrage benötigt eine Projektbeschreibung.")
        if not attached_programs:
            raise AdvisorSessionError("Klärungsanfrage benötigt ein Förderprogramm.")
    elif scenario == "project_chat":
        if not (project_text or "").strip():
            raise AdvisorSessionError("Projektberatung benötigt eine Projektbeschreibung.")
    else:
        raise AdvisorSessionError(f"Unbekanntes Szenario: {scenario}")


def _kebab(scenario: AdvisorScenario) -> str:
    return scenario.replace("_", "-")


async def _stream_graph(
    session_id: str,
    inputs: Optional[dict],
    scenario: Optional[AdvisorScenario] = None,
    turn_kind: str = "continue",
) -> AsyncIterator[StreamEvent]:
    """Stream LLM token chunks from a single graph turn.

    Tags/metadata follow the multi-tag kebab-case pattern used by other
    assistants (see `routers/matching.py`'s extractor invocation), so
    LangSmith traces are filterable by component, scenario, and turn type.
    """
    tags = ["advisor", "advisor-chat"]
    if scenario:
        tags.append(f"advisor-{_kebab(scenario)}")
    tags.append(f"advisor-turn-{turn_kind}")

    config = RunnableConfig(
        configurable={"thread_id": session_id},
        tags=tags,
        metadata={
            "component": "advisor",
            "source": "advisor-api",
            "session_id": session_id,
            "scenario": scenario,
            "turn_kind": turn_kind,
        },
        run_name=f"advisor-{_kebab(scenario)}" if scenario else "advisor-turn",
    )

    try:
        async for chunk, _ in advisor_graph.astream(
            inputs,
            config=config,
            stream_mode="messages",
        ):
            if isinstance(chunk, (AIMessage, AIMessageChunk)):
                text = chunk.content
                if isinstance(text, str) and text:
                    yield {"type": "chunk", "text": text}
                elif isinstance(text, list):
                    # Some providers stream content as a list of parts
                    for part in text:
                        if isinstance(part, dict) and isinstance(
                            part.get("text"), str
                        ):
                            yield {"type": "chunk", "text": part["text"]}
    except Exception as e:
        logger.exception("Advisor graph stream failed (session=%s): %s", session_id, e)
        yield {"type": "error", "message": f"{type(e).__name__}: {e}"}
        return

    yield {"type": "done"}


async def start_session(
    scenario: AdvisorScenario,
    project_text: Optional[str],
    initial_message: str,
    attached_program_ids: Optional[List[UUID]] = None,
    attachments: Optional[List[AttachmentItem]] = None,
) -> AsyncIterator[StreamEvent]:
    """Create a new advisor session and stream the first AI response.

    Composes turn-1 input as:
      [SystemMessage(stable role + style + language + suggestions rule),
       HumanMessage(user's authored opening line wrapping the `<PROJEKT>`
                    block; step-1 uploaded documents inserted as `<ANHÄNGE>`;
                    @-mentioned programs appended as `<ERWÄHNTE FÖRDERPROGRAMME>`)]

    `initial_message`: the user-authored opening line (the frontend always
    provides one — either the user's typed text/starter chip for the FAB
    path, or the Klären-templated "Passt mein Projekt zu @X?" phrasing).

    `attached_program_ids`: programs the user @-mentioned in the first
    message. Each is fetched and its name/description appended.

    `attachments`: step-1 uploaded documents. Captured at session start
    and frozen for the session's lifetime — subsequent uploads on step 1
    do NOT reach this session (the user starts a "Neuer Chat" instead).
    """
    session_id = str(uuid.uuid4())
    yield {"type": "session", "session_id": session_id}

    try:
        attached_programs = await _fetch_attached_programs(attached_program_ids)
        _validate_context(scenario, project_text, attached_programs)
    except AdvisorSessionError as e:
        logger.warning("Advisor session start rejected: %s", e)
        yield {"type": "error", "message": str(e)}
        return

    system_prompt = SYSTEM_PROMPT_BY_SCENARIO[scenario]
    human_text = render_llm_human_message(
        user_first_message=initial_message,
        project_text=project_text,
        attached_programs=attached_programs,
        documents=attachments,
    )

    inputs = {
        "messages": [
            SystemMessage(content=system_prompt),
            HumanMessage(content=human_text),
        ],
        "scenario": scenario,
    }
    async for ev in _stream_graph(
        session_id, inputs, scenario=scenario, turn_kind="start"
    ):
        yield ev


async def continue_session(
    session_id: str,
    message: str,
    attached_program_ids: Optional[List[UUID]] = None,
) -> AsyncIterator[StreamEvent]:
    """Append a user message to an existing session and stream the response.

    `attached_program_ids`: programs the user @-mentioned in this turn.
    Their description gets appended to the HumanMessage as a context block
    so the model can reason about them in addition to whatever it remembers
    from the conversation so far.
    """
    attached_programs = await _fetch_attached_programs(attached_program_ids)
    human_text = message + render_attachments_block(attached_programs)
    inputs = {"messages": [HumanMessage(content=human_text)]}
    async for ev in _stream_graph(session_id, inputs, turn_kind="continue"):
        yield ev


async def regenerate_session(session_id: str) -> AsyncIterator[StreamEvent]:
    """Drop the last AI message in the session and re-stream a new one.

    Reads the current checkpointed state, identifies the most recent AI
    message, removes it via `RemoveMessage`, and re-invokes the graph with
    no new input — the graph resumes from the trimmed state, generates a
    fresh response, and streams it.
    """
    config = RunnableConfig(configurable={"thread_id": session_id})

    try:
        state = await advisor_graph.aget_state(config)
    except Exception as e:
        logger.warning("Advisor regenerate: aget_state failed for %s: %s", session_id, e)
        yield {"type": "error", "message": "Sitzung nicht gefunden"}
        return

    messages = (state.values or {}).get("messages", [])
    if not messages:
        yield {"type": "error", "message": "Sitzung ist leer; nichts zu wiederholen"}
        return

    last = messages[-1]
    if not isinstance(last, (AIMessage, AIMessageChunk)):
        yield {
            "type": "error",
            "message": "Letzte Nachricht ist keine KI-Antwort",
        }
        return

    last_id = getattr(last, "id", None)
    if not last_id:
        yield {
            "type": "error",
            "message": "Letzte Antwort hat keine ID; Wiederholung nicht möglich",
        }
        return

    try:
        await advisor_graph.aupdate_state(
            config, {"messages": [RemoveMessage(id=last_id)]}
        )
    except Exception as e:
        logger.exception(
            "Advisor regenerate: aupdate_state failed for %s: %s", session_id, e
        )
        yield {"type": "error", "message": "Konnte alte Antwort nicht entfernen"}
        return

    scenario = (state.values or {}).get("scenario")
    # NB: pass an empty messages dict (not None). A completed thread is
    # already past END — `astream(None, config)` resumes "nothing left to
    # do" and yields no chunks. An empty `{"messages": []}` is a no-op for
    # the add_messages reducer but kicks off a fresh START → call_model
    # run over the trimmed state.
    async for ev in _stream_graph(
        session_id,
        {"messages": []},
        scenario=scenario,
        turn_kind="regenerate",
    ):
        yield ev


__all__ = [
    "start_session",
    "continue_session",
    "regenerate_session",
    "AdvisorSessionError",
    "StreamEvent",
]
