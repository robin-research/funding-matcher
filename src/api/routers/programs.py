"""Program detail endpoints for fetching full program information."""
from __future__ import annotations

import logging
from typing import List
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from src.search.schemas import ProgramDetail, ProgramBatchRequest, ProgramBatchResponse
from src.search.programs_repo import (
    fetch_program_details_by_ids,
    search_programs_by_name,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/programs", tags=["programs"])


class ProgramSearchHit(BaseModel):
    id: str
    name: str
    organization: str = ""


@router.get(
    "/search",
    response_model=List[ProgramSearchHit],
    summary="Search funding programs by name (for @-mention autocomplete)",
)
async def search_programs(
    q: str = Query("", description="Name substring; empty returns the first programs in the dataset"),
    dataset: str = Query("default", description="Dataset to search within"),
    limit: int = Query(10, ge=1, le=50),
) -> List[ProgramSearchHit]:
    """Lightweight name-substring search scoped to one dataset.

    Returns up to `limit` programs as `{id, name}` ordered by name.
    Registered before `/{program_id}` so the literal path takes precedence
    over the UUID-typed path param.
    """
    hits = await search_programs_by_name(q=q, dataset=dataset, limit=limit)
    return [ProgramSearchHit(**h) for h in hits]


@router.get("/{program_id}", response_model=ProgramDetail, summary="Get program details")
async def get_program_detail(program_id: UUID) -> ProgramDetail:
    """Fetch full details for a single funding program by ID.

    Args:
        program_id: UUID of the funding program

    Returns:
        ProgramDetail with all available fields

    Raises:
        HTTPException 404: If program not found
    """
    logger.info("Fetching program detail for id=%s", program_id)

    result = await fetch_program_details_by_ids([program_id])

    if program_id not in result:
        logger.warning("Program not found: id=%s", program_id)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Programm mit ID {program_id} nicht gefunden",
        )

    program_data = result[program_id]
    return ProgramDetail(**program_data)


@router.post("/batch", response_model=ProgramBatchResponse, summary="Batch fetch program details")
async def batch_get_program_details(request: ProgramBatchRequest) -> ProgramBatchResponse:
    """Fetch full details for multiple funding programs by IDs.

    Efficiently fetches program details in batches. Missing IDs are silently omitted
    from the response (no error raised).

    Args:
        request: ProgramBatchRequest with list of program UUIDs

    Returns:
        ProgramBatchResponse with dictionary mapping IDs to program details
    """
    logger.info("Batch fetching %d program(s)", len(request.ids))

    if not request.ids:
        logger.warning("Empty ID list in batch request")
        return ProgramBatchResponse(programs={})

    result = await fetch_program_details_by_ids(request.ids)

    # Convert raw dicts to ProgramDetail models
    programs = {
        program_id: ProgramDetail(**program_data)
        for program_id, program_data in result.items()
    }

    if len(programs) < len(request.ids):
        missing_count = len(request.ids) - len(programs)
        logger.warning("Batch request: %d program(s) not found", missing_count)

    logger.info("Batch fetch returned %d program(s)", len(programs))
    return ProgramBatchResponse(programs=programs)
