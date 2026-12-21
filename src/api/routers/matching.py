from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import Field, model_validator
from langchain_core.runnables import RunnableConfig
from langchain_core.messages import HumanMessage

from src.api.routers.attachments import AttachmentItem, build_context_text
from src.search.pipeline import SearchPipeline
from src.search.schemas import (
    SearchRequest,
    SearchResponse,
    PipelineParams,
)
from src.assistants.extractor.graph import graph as extractor_graph
from models.project import Project
from src.search.retrieval import Retriever
from src.vectorstore.embeddings import Embedder
from src.search.missing_info import MissingFieldsEvaluator
from src.search.programs_repo import fetch_program_listings_by_ids

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/matching", tags=["matching"])

# Create long-lived instances once per process
_embedder = Embedder()
_retriever = Retriever(embedder=_embedder)
_pipeline = SearchPipeline(retriever=_retriever)

class MatchingSearchRequest(PipelineParams):
    """API request: free-text project (+ optional attachments + structured
    project). The combined text (text + attachments) feeds both the
    extractor (when `project` is absent) and the retrieval query.
    """
    text: str | None = Field(
        None,
        description="Free-text project description to extract into a Project",
    )
    project: Project | None = Field(
        None,
        description="Structured Project; if given, extractor is skipped",
    )
    dataset: str = Field(
        "default",
        description="Dataset to search (funding_programs.dataset), e.g. 'default'",
    )
    attachments: Optional[List[AttachmentItem]] = Field(
        None,
        description=(
            "Documents the user uploaded on step 1. Combined server-side with "
            "`text` into the unified context that drives both extraction (when "
            "`project` is absent) and the retrieval query — so the retriever's "
            "dense+BM25 hybrid sees the full input. Cohere truncates the dense "
            "side at ~512 tokens; BM25 covers the tail."
        ),
    )

    @model_validator(mode="after")
    def at_least_project_or_text(self):
        has_text = bool((self.text or "").strip()) or bool(self.attachments)
        if not self.project and not has_text:
            raise ValueError(
                "Provide either 'project' or non-empty 'text'/'attachments'"
            )
        return self

# Support both "/search" and "/search/" to avoid 307 redirects between forms
@router.post("/search", response_model=SearchResponse, summary="Run search pipeline")
async def search(req: "MatchingSearchRequest") -> SearchResponse:
    # Server-side combining: text + attachments → unified context string.
    # Both the extractor (when project is absent) and the retrieval query
    # downstream operate on this same combined text — so the user's attached
    # documents flow through every stage of the search.
    combined_text = build_context_text(req.text, req.attachments)

    # Adapt flexible input into the internal SearchRequest
    project = req.project
    if project is None:
        if not combined_text:
            raise HTTPException(status_code=400, detail="Bitte geben Sie eine Projektbeschreibung ein.")
        extraction = extractor_graph.invoke(
            {"messages": [HumanMessage(content=combined_text)]},
            RunnableConfig(
                configurable={},
                tags=["extraction", "project-extraction", "matching-search"],
                metadata={"component": "extractor", "source": "matching-api"}
            ),
        ).get("agent_response")  # type: ignore[arg-type]
        # The extractor returns an ExtractedProject ({value, quote, reasoning} per field); convert it
        # to a plain Project the same way /project/extract does.
        if hasattr(extraction, "to_project"):
            project_raw = extraction.to_project()
        else:
            project_raw = extraction.get("project") if isinstance(extraction, dict) else getattr(extraction, "project", None)
        if isinstance(project_raw, dict):
            project = Project.model_validate(project_raw)
        elif isinstance(project_raw, Project):
            project = project_raw
        else:
            raise HTTPException(status_code=500, detail="Auswertung der Projektbeschreibung fehlgeschlagen.")

    # The combined text (project description + attachments) is the retrieval
    # query, so attachments contribute to both dense (Cohere, with server-side
    # truncation) and BM25 retrieval.
    if not combined_text:
        raise HTTPException(status_code=400, detail="Leere Suchanfrage.")

    search_request = SearchRequest(
        query=combined_text,
        project=project,
        retrieve_limit=req.retrieve_limit,
        conformance_top_k=req.conformance_top_k,
        ranking_strategy=req.ranking_strategy,
        dataset=req.dataset,
    )
    response = await _pipeline.arun(search_request)

    # Enrich with DB-backed program listings and compute missing-field stats
    try:
        # 1) Enrich with program summaries from SQL by UUID ids
        ids = [item.id for item in response.items]
        listings_by_id = await fetch_program_listings_by_ids(ids)

        # Attach program data directly to items and also include map in metadata
        for it in response.items:
            data = listings_by_id.get(it.id)
            if data:
                # Assign as plain dict; Pydantic will coerce to FundingProgramListing
                it.program_data = data  # type: ignore[assignment]

        evaluator = MissingFieldsEvaluator()
        missing_fields_counts = evaluator.evaluate(response.items)

        # Enrich the counter dict with 'user' prompt for each field
        enriched_counts = {}
        for field_name, count in missing_fields_counts.items():
            field = Project.model_fields.get(field_name)
            user_str = None
            if field:
                extra = field.json_schema_extra or {}
                ctx = extra.get("contextual_description", {})
                user_str = ctx.get("user")
            enriched_counts[field_name] = {
                "count": count,
                "user": user_str,
            }
        # Merge into metadata without overwriting unrelated keys
        meta = dict(response.metadata or {})
        meta.update({
            "missing_fields_counts": enriched_counts,
        })
        response.metadata = meta
    except Exception as e:
        # Non-fatal: keep response even if enrichment fails
        logger.exception(
            "Failed to enrich search response with program listings and stats. "
            "Returning results without enrichment. Items count: %d",
            len(response.items)
        )
        # Add error to metadata for visibility
        if response.metadata is None:
            response.metadata = {}
        response.metadata["enrichment_error"] = str(e)

    return response



__all__ = ["router"]
