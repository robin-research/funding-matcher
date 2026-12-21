"""Advisor chat endpoints with SSE streaming.

Two endpoints:
- `POST /advisor/sessions`           — create a session, seed it, stream first turn
- `POST /advisor/sessions/{id}/messages` — append a user message, stream the reply

Stream framing is text/event-stream. Each event is `data: <json>\\n\\n` with a
`type` field: `session` (session_id), `chunk` (incremental text), `done`, or
`error`.
"""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator, List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from src.api.routers.attachments import AttachmentItem
from src.assistants.advisor.service import (
    StreamEvent,
    continue_session,
    regenerate_session,
    start_session,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/advisor", tags=["advisor"])


AdvisorScenarioField = Literal["clarify_fit", "project_chat"]


class AdvisorStartRequest(BaseModel):
    scenario: AdvisorScenarioField = Field(
        ..., description="Which advisor scenario to seed the session with"
    )
    project_text: Optional[str] = Field(
        None,
        description="Raw project description (required for both scenarios).",
    )
    initial_message: str = Field(
        ...,
        description=(
            "User-authored opening line. The backend wraps it with the "
            "scenario's context block. For Klären, the frontend uses a "
            "templated phrasing ('Passt mein Projekt zu @X?'); for the "
            "FAB project_chat, it's the user's typed text or a starter chip."
        ),
    )
    attached_program_ids: Optional[List[UUID]] = Field(
        None,
        description=(
            "Programs @-mentioned by the user in the first turn. Their "
            "name + description get appended to the HumanMessage as a "
            "context block so the model can reason about them."
        ),
    )
    attachments: Optional[List[AttachmentItem]] = Field(
        None,
        description=(
            "Documents the user uploaded on step 1 — captured at session "
            "start. Rendered as `<ANHÄNGE>` block in the first HumanMessage "
            "parallel to `<PROJEKT>` and `<ERWÄHNTE FÖRDERPROGRAMME>`. "
            "Frozen for the lifetime of the session; the user starts a new "
            "chat to pick up changed uploads."
        ),
    )
    dataset: Optional[str] = Field(
        None,
        description="Dataset of the current session (used for telemetry/scoping).",
    )

    @model_validator(mode="after")
    def _required_context_for_scenario(self):
        if self.scenario == "clarify_fit":
            if not (self.project_text or "").strip():
                raise ValueError("clarify_fit requires non-empty project_text")
            if not self.attached_program_ids:
                raise ValueError("clarify_fit requires attached_program_ids")
        elif self.scenario == "project_chat":
            if not (self.project_text or "").strip():
                raise ValueError("project_chat requires non-empty project_text")
        return self


class AdvisorMessageRequest(BaseModel):
    message: str = Field(..., min_length=1, description="User message to append")
    attached_program_ids: Optional[List[UUID]] = Field(
        None,
        description=(
            "Programs @-mentioned by the user in this turn. Their "
            "description gets appended to the HumanMessage as a context block."
        ),
    )


def _sse(event: StreamEvent) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


async def _sse_stream(events: AsyncIterator[StreamEvent]) -> AsyncIterator[str]:
    async for ev in events:
        yield _sse(ev)


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@router.post("/sessions", summary="Start a new advisor session and stream the first turn")
async def post_session(req: AdvisorStartRequest) -> StreamingResponse:
    logger.info(
        "Advisor session start: scenario=%s project_text_len=%s attached=%d",
        req.scenario,
        len(req.project_text or ""),
        len(req.attached_program_ids or []),
    )
    events = start_session(
        scenario=req.scenario,
        project_text=req.project_text,
        initial_message=req.initial_message,
        attached_program_ids=req.attached_program_ids,
        attachments=req.attachments,
    )
    return StreamingResponse(
        _sse_stream(events),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post(
    "/sessions/{session_id}/messages",
    summary="Append a user message to an advisor session and stream the reply",
)
async def post_message(session_id: str, req: AdvisorMessageRequest) -> StreamingResponse:
    if not session_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="session_id ist erforderlich",
        )
    logger.info(
        "Advisor message: session=%s message_len=%d attached=%d",
        session_id,
        len(req.message),
        len(req.attached_program_ids or []),
    )
    events = continue_session(
        session_id=session_id,
        message=req.message,
        attached_program_ids=req.attached_program_ids,
    )
    return StreamingResponse(
        _sse_stream(events),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post(
    "/sessions/{session_id}/regenerate",
    summary="Drop the last AI message and stream a fresh one for the same turn",
)
async def post_regenerate(session_id: str) -> StreamingResponse:
    if not session_id.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="session_id ist erforderlich",
        )
    logger.info("Advisor regenerate: session=%s", session_id)
    events = regenerate_session(session_id=session_id)
    return StreamingResponse(
        _sse_stream(events),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


__all__ = ["router"]
