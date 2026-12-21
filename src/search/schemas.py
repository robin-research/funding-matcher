from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from enum import Enum
from pydantic import BaseModel, Field, model_validator

from models.eligibility import EligibilityResult
from models.project import Project


class SearchItem(BaseModel):
    id: UUID
    text: Optional[str] = None
    distance: Optional[float] = None  # Milvus hybrid score (higher is better)
    reranker_score: Optional[float] = None  # Cross-encoder score if applied
    eligibility_result: Optional[EligibilityResult] = (
        None  # Full structured eligibility result
    )
    composite_score: Optional[float] = None  # Ranking ensemble aggregate
    # Optional enriched funding program data (attached post-pipeline in the API layer)
    program_data: Optional["FundingProgramListing"] = None


class FundingProgramListing(BaseModel):
    """Minimal program data to display to users in search results."""
    name: str
    organization: str
    url: str
    description: str
    # GLiNER tagger output. `tags` carries the full structured shape (entity
    # lists with start/end offsets + theme labels with confidences) that the
    # detail view needs for inline highlights. `themes` is a denormalized
    # flat list of theme labels used by the UI for cheap chip rendering and
    # the third-stage filter.
    tags: Optional[Dict[str, Any]] = None
    themes: Optional[List[str]] = None


class RankingStrategy(str, Enum):
    bucketed = "bucketed"
    additive = "additive"
    multiplicative = "multiplicative"


class PipelineParams(BaseModel):
    # Defaults cover the whole dataset (largest ~1.3k): retrieve+display all, and
    # run the eligibility check on all of them. conformance_top_k <= retrieve_limit.
    retrieve_limit: int = Field(5000, ge=1)
    conformance_top_k: int = Field(5000, ge=1)
    ranking_strategy: RankingStrategy = RankingStrategy.bucketed

    @model_validator(mode="after")
    def _validate_limits(self):
        if self.conformance_top_k > self.retrieve_limit:
            raise ValueError("conformance_top_k must be <= retrieve_limit")
        return self


class SearchRequest(PipelineParams):
    query: str
    project: Project
    dataset: str = "default"


class SearchResponse(BaseModel):
    items: List[SearchItem]
    metadata: Optional[dict] = None
    debug: Optional[dict] = None


class ProgramDetail(BaseModel):
    """Full program details for individual or batch fetching."""
    id: UUID
    created_at: datetime
    name: str
    organization: str
    url: str
    description: Optional[str] = None
    tags: Optional[Dict[str, Any]] = None
    themes: Optional[List[str]] = None
    # Scraper provenance (null for seeded programs): provided_urls, canonical_urls,
    # sources [{title,url,type}], pdf_followed, split_uncertain, notes.
    source_meta: Optional[Dict[str, Any]] = None
    # Future extensions:
    # code: Optional[str] = None  # Expose for transparency?
    # qa_history: Optional[List[...]] = None


class ProgramBatchRequest(BaseModel):
    """Request schema for batch program detail fetching."""
    ids: List[UUID] = Field(..., description="List of program UUIDs to fetch")


class ProgramBatchResponse(BaseModel):
    """Response schema for batch program detail fetching."""
    programs: Dict[UUID, ProgramDetail] = Field(
        ...,
        description="Dictionary mapping program IDs to their details"
    )
