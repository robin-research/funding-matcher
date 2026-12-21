"""Ingestion endpoints: enqueue scrape jobs, review staging, promote/reject.

The scraper worker fills ``scraped_programs`` (staging); a curator reviews here and
promotes approved rows into ``funding_programs``. Promotion is a deliberate decision:
``promotion_target=null`` creates a new program, a UUID updates that existing one.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from src.ingestion import repo

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ingest", tags=["ingest"])


# --- models --------------------------------------------------------------------
class UrlSeed(BaseModel):
    url: str
    comment: Optional[str] = None


class EnqueueRequest(BaseModel):
    provided_urls: List[UrlSeed] = Field(..., min_length=1)
    dataset: str = "default"
    requested_by: Optional[str] = None
    tier: str = Field(
        default="standard",
        description="Scraping budget tier: sparsam | standard | gruendlich.",
    )


class EnqueueResponse(BaseModel):
    job_id: str
    status: str


class PromoteRequest(BaseModel):
    staging_id: UUID
    promotion_target: Optional[UUID] = Field(
        default=None,
        description="null = create a NEW program; a funding_programs id = UPDATE it.",
    )
    reviewer: Optional[str] = None
    overrides: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional curator edits: name, organization, url, description.",
    )


class PromoteResponse(BaseModel):
    program_id: str
    action: str  # "created" | "updated"


class RejectRequest(BaseModel):
    staging_id: UUID
    reviewer: Optional[str] = None
    reason: Optional[str] = None


class PromoteAllRequest(BaseModel):
    dataset: Optional[str] = None
    reviewer: Optional[str] = None


class MarkHarmlessRequest(BaseModel):
    """Mark a diff hunk on a reference as a harmless recurring change. `url` = the reference;
    `hunk` = that hunk's unified-diff body lines (' ' context / '-' removed / '+' added)."""
    url: str
    hunk: List[str]


class ResolveSourceRequest(BaseModel):
    """Accept a reference's current content as the new baseline (re-anchor). `url` = the
    reference. Use after reviewing a real change and updating the program description."""
    url: str


class SourceDecision(BaseModel):
    """One per-hunk decision: `index` into the reviewed diff's hunks; `action` = ignore (rule) or
    adopt (accept just that hunk into the anchor). Unlisted hunks are left flagged."""
    index: int
    action: Literal["ignore", "adopt"]


class ApplySourceDecisionsRequest(BaseModel):
    """A transaction of per-hunk decisions on a reference. `base_sig` is the reviewed diff's
    signature (from GET .../sources) — the optimistic-concurrency guard; a 409 means the source
    changed since and it must be re-reviewed."""
    url: str
    base_sig: str
    decisions: List[SourceDecision]


class RevertDescriptionRequest(BaseModel):
    """Restore a prior description version. ``revision_id`` = the version to return to (from GET
    .../revisions). A revert restores the description AND the reference list. ``reflag_sources`` is
    off by default — re-flagging would just make the agent re-resolve the change; a plain revert is
    what the curator wants."""
    revision_id: str
    reflag_sources: bool = False


class RevertRevisionItemRequest(BaseModel):
    """Partially revert ONE part of a revision instead of the whole version. ``kind='description'``
    rolls the served text back to what it was before this revision; ``kind='source'`` undoes just
    this revision's change to ``url`` (drop an added ref, restore a removed one, or reverse a
    replace). Each partial revert is itself recorded and re-revertible."""
    kind: Literal["description", "source"]
    url: Optional[str] = None


class ProgramUpdate(BaseModel):
    """Curator edits to a live funding program. Only set fields are written
    (PATCH semantics). Editing ``description`` re-triggers embedding/tags/code;
    editing ``themes`` alone persists (the tagger keys on description)."""
    name: Optional[str] = None
    organization: Optional[str] = None
    url: Optional[str] = None
    description: Optional[str] = None
    group_id: Optional[str] = None
    language: Optional[str] = None
    themes: Optional[List[str]] = None
    source_meta: Optional[Dict[str, Any]] = None  # references (sources) + provenance
    tags: Optional[Dict[str, Any]] = None          # NER entities incl. target_region
    # Visibility: true = keep + keep monitoring, but exclude from every search path.
    # Must stay in sync with repo._EDITABLE_PROGRAM_FIELDS — a field missing HERE is
    # silently dropped by Pydantic, so the PATCH would 200 and change nothing.
    hidden: Optional[bool] = None


# --- endpoints -----------------------------------------------------------------
@router.post("/jobs", response_model=EnqueueResponse, summary="Enqueue a scrape job")
async def enqueue_job(req: EnqueueRequest) -> EnqueueResponse:
    """Queue one funding program (its seed URLs) for the scraper worker."""
    row = repo.enqueue_job(
        provided_urls=[s.model_dump() for s in req.provided_urls],
        dataset=req.dataset,
        requested_by=req.requested_by,
        tier=req.tier,
    )
    return EnqueueResponse(job_id=str(row.get("id")), status=row.get("status", "queued"))


@router.get("/jobs", summary="List recent scrape jobs and their status")
async def list_jobs(
    status: Optional[str] = Query(None, description="queued | claimed | done | error"),
    limit: int = Query(20, ge=1, le=100),
) -> List[Dict[str, Any]]:
    return repo.list_jobs(status=status, limit=limit)


@router.get("/staging", summary="List staged (scraped) programs awaiting review")
async def list_staging(
    review_status: str = Query("pending", description="pending | approved | rejected | (empty for all)"),
    dataset: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
) -> List[Dict[str, Any]]:
    return repo.list_staging(
        review_status=review_status or None, dataset=dataset, limit=limit
    )


@router.get("/staging/{staging_id}", summary="Get one staged program (full detail)")
async def get_staging(staging_id: UUID) -> Dict[str, Any]:
    row = repo.get_staging(staging_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Staging row {staging_id} not found")
    return row


@router.post("/staging/{staging_id}/generate", summary="Generate code + tags for review")
async def generate_staging(staging_id: UUID) -> Dict[str, Any]:
    """Kick off review-time code + tag generation (async; poll the staging row's
    code_status / tags_status for progress)."""
    try:
        return repo.generate_staging(staging_id)
    except repo.StagingNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Staging row {staging_id} not found")
    except repo.StagingConflict as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))


@router.post("/promote", response_model=PromoteResponse, summary="Promote a staged program")
async def promote(req: PromoteRequest) -> PromoteResponse:
    """Approve a staged program and write it into funding_programs (insert or update)."""
    try:
        result = repo.promote(
            staging_id=req.staging_id,
            promotion_target=req.promotion_target,
            reviewer=req.reviewer,
            overrides=req.overrides,
        )
    except repo.StagingNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Staging row {req.staging_id} not found")
    except repo.PromotionTargetNotFound:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"promotion_target {req.promotion_target} not found"
        )
    except repo.StagingConflict as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))
    except repo.DuplicateProgram as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))
    return PromoteResponse(**result)


@router.post("/promote-all", summary="Bulk-promote all pending staged programs (as new)")
async def promote_all(req: PromoteAllRequest) -> Dict[str, Any]:
    """Accept-all: promote every pending staged program as a new program. Per-row
    failures are reported, not fatal."""
    return repo.promote_all(dataset=req.dataset, reviewer=req.reviewer)


@router.post("/reject", summary="Reject a staged program")
async def reject(req: RejectRequest) -> Dict[str, Any]:
    try:
        return repo.reject(req.staging_id, reviewer=req.reviewer, reason=req.reason)
    except repo.StagingNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Staging row {req.staging_id} not found")
    except repo.StagingConflict as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))


@router.get("/duplicates", summary="Existing programs sharing any reference URL with a staged program")
async def duplicates(
    staging_id: UUID = Query(..., description="Staged program id to check for duplicates"),
    exclude_id: Optional[str] = Query(None),
) -> List[Dict[str, Any]]:
    return repo.find_duplicate_programs(staging_id, exclude_id=exclude_id)


# --- live program browse / edit / delete (admin curation) ----------------------
@router.get("/programs", summary="List live funding programs (browse/search)")
async def list_programs(
    dataset: Optional[str] = Query(None),
    q: Optional[str] = Query(None, description="Name substring filter"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    obsolete: Optional[bool] = Query(None, description="true = only content-changed programs"),
    unreachable: Optional[bool] = Query(None, description="true = only source-unreachable programs"),
    unverifiable: Optional[bool] = Query(None, description="true = only unverifiable (Nicht prüfbar)"),
    needs_review: Optional[bool] = Query(None, description="true = ACKNOWLEDGE queue (unconfirmed applied agent changes)"),
    needs_approval: Optional[bool] = Query(None, description="true = ACTION queue (major changes + needs_human deferrals)"),
    hidden: Optional[bool] = Query(None, description="true = only hidden (excluded from search); false = only visible; omit = both"),
    sort: Optional[str] = Query(None, description="Sort: name | checked | updated | created (default name)"),
) -> Dict[str, Any]:
    return repo.list_programs(
        dataset=dataset, q=q, limit=limit, offset=offset,
        obsolete=obsolete, unreachable=unreachable, unverifiable=unverifiable,
        needs_review=needs_review, needs_approval=needs_approval, hidden=hidden, sort=sort,
    )


@router.get("/programs/{program_id}/sources", summary="Per-source (Referenz) freshness detail")
async def program_sources(program_id: UUID) -> List[Dict[str, Any]]:
    """Each reference's status + change-history + the nature of a change (verdict/summary
    and a git-style diff for HTML / a header delta for PDF)."""
    return repo.list_source_freshness(program_id)


@router.post("/programs/{program_id}/sources/ignore", summary="Mark a diff hunk as harmless")
async def mark_source_harmless(program_id: UUID, req: MarkHarmlessRequest) -> Dict[str, Any]:
    """Store a context-anchored ignore rule so this recurring change stops flipping the
    signature, and re-anchor the reference. 422 if the hunk has no stable context to anchor."""
    try:
        return repo.mark_source_harmless(program_id, req.url, req.hunk)
    except ValueError as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(err))
    except repo.ProgramNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source not found for program {program_id}")


@router.delete("/programs/{program_id}/sources/ignore/{rule_id}", summary="Remove an ignore rule")
async def unignore_source(program_id: UUID, rule_id: str, url: str) -> Dict[str, Any]:
    """Undo a harmless-mark (`url` = the reference). The region diffs again on the next check."""
    try:
        return repo.unignore_source(program_id, url, rule_id)
    except repo.ProgramNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source not found for program {program_id}")


@router.post("/programs/{program_id}/sources/resolve", summary="Accept the current version")
async def resolve_source(program_id: UUID, req: ResolveSourceRequest) -> Dict[str, Any]:
    """Re-anchor a reference to its current content (keeps ignore rules). Clears the change
    once the curator has reviewed it and updated the description."""
    try:
        return repo.resolve_source(program_id, req.url)
    except repo.ProgramNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source not found for program {program_id}")


@router.post("/programs/{program_id}/sources/apply", summary="Apply per-hunk decisions (batch)")
async def apply_source_decisions(program_id: UUID, req: ApplySourceDecisionsRequest) -> Dict[str, Any]:
    """Atomically apply a batch of per-hunk decisions (ignore = rule, adopt = accept into the
    anchor). 409 if the reviewed diff has changed since `base_sig` was issued (re-review needed)."""
    try:
        return repo.apply_source_decisions(
            program_id, req.url, req.base_sig, [d.model_dump() for d in req.decisions]
        )
    except repo.SourceDiffConflict as err:
        raise HTTPException(status.HTTP_409_CONFLICT, str(err))
    except repo.ProgramNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source not found for program {program_id}")


@router.get("/programs/{program_id}/revisions", summary="Description revision history")
async def program_revisions(program_id: UUID) -> List[Dict[str, Any]]:
    """The program's description version history (newest first): rescraper updates, curator edits,
    reverts, and the no-op audit rows (no_change_needed / needs_human). Drives the „Beschreibungs-
    Verlauf" timeline and the revert control."""
    return repo.list_revisions(program_id)


@router.post("/programs/{program_id}/revisions/revert", summary="Restore a prior description version")
async def revert_description(program_id: UUID, req: RevertDescriptionRequest) -> Dict[str, Any]:
    """Restore a previous description version (appends a new „revert" revision). If
    ``reflag_sources``, the sources that version anchored are re-flagged so the change resurfaces."""
    try:
        return repo.revert_description(program_id, req.revision_id, req.reflag_sources)
    except repo.ProgramNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Revision not found for program {program_id}")
    except repo.IngestError as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(err))


@router.post("/programs/{program_id}/revisions/{revision_id}/revert-item", summary="Partially revert one part of a revision")
async def revert_revision_item(program_id: UUID, revision_id: str, req: RevertRevisionItemRequest) -> Dict[str, Any]:
    """Undo a single part of a revision (one reference change, or the description) rather than the
    whole version — so the curator can e.g. drop just an added link or restore just a removed one.
    Appends a new „revert" revision (itself re-revertible)."""
    try:
        return repo.revert_revision_item(program_id, revision_id, req.kind, req.url)
    except repo.ProgramNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Revision not found for program {program_id}")
    except repo.IngestError as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(err))


@router.post("/programs/{program_id}/major-change/approve", summary="Approve a frozen major source change")
async def approve_major_change(program_id: UUID) -> Dict[str, Any]:
    """Human „Genehmigen" of a gated major change (redesign/hijack candidate): clear the freeze and
    enqueue a rescrape so the description is updated from the now-approved content."""
    return repo.approve_major_change(program_id)


@router.post("/programs/{program_id}/major-change/dismiss", summary="Dismiss a frozen major source change")
async def dismiss_major_change(program_id: UUID) -> Dict[str, Any]:
    """Human „Verwerfen" of a gated major change: accept the new content as the baseline (re-anchor)
    without rewriting the description. (For a hijack, remove/replace the reference instead.)"""
    return repo.dismiss_major_change(program_id)


@router.post("/programs/{program_id}/revisions/{revision_id}/confirm", summary="Mark an agent change reviewed")
async def confirm_revision(program_id: UUID, revision_id: str) -> Dict[str, Any]:
    """Curator „Bestätigen": mark one agent revision reviewed so it drops out of the
    „ungeprüfte Agenten-Änderungen" queue."""
    return repo.confirm_revision(program_id, revision_id)


@router.get("/programs/{program_id}", summary="Get a live funding program (full, incl. code)")
async def get_program(program_id: UUID) -> Dict[str, Any]:
    row = repo.get_program(program_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Program {program_id} not found")
    return row


@router.patch("/programs/{program_id}", summary="Edit a live funding program")
async def update_program(program_id: UUID, req: ProgramUpdate) -> Dict[str, Any]:
    try:
        return repo.update_program(program_id, req.model_dump(exclude_unset=True))
    except repo.ProgramNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Program {program_id} not found")


@router.delete("/programs/{program_id}", summary="Hard-delete a live funding program")
async def delete_program(program_id: UUID) -> Dict[str, Any]:
    try:
        return repo.delete_program(program_id)
    except repo.ProgramNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Program {program_id} not found")
