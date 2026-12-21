"""Output contract for funding_extraction.

These dataclasses are the stable shape of the extractor's output. Adding
fields here without bumping SCHEMA_VERSION is fine if downstream code is
permissive; renaming, removing, or changing semantics requires a major bump.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class EntitySpan:
    """A single extracted NER span with character offsets into `body`."""
    text: str
    confidence: float
    start: int
    end: int


@dataclass(slots=True)
class ClassificationLabel:
    """A label firing for a classification task."""
    label: str
    confidence: float


@dataclass(slots=True)
class FundingTags:
    """The four NER entity types plus the theme classification task.

    All lists may be empty if the model found nothing above threshold.
    """
    funding_amount: list[EntitySpan] = field(default_factory=list)
    important_dates: list[EntitySpan] = field(default_factory=list)
    target_region: list[EntitySpan] = field(default_factory=list)
    eligible_applicant: list[EntitySpan] = field(default_factory=list)
    theme: list[ClassificationLabel] = field(default_factory=list)


@dataclass(slots=True)
class FundingExtractionResult:
    """One enriched funding-program record.

    Fields:
      - schema_version: SCHEMA_VERSION at extraction time. Used by consumers to
        detect stale records when the schema is bumped.
      - title: program title (passed in by the caller; not extracted).
      - body: the raw program description fed to the model. Required for the
        consumer UI to render highlighted entity spans using `tags.*.start/end`.
      - url: optional source URL for traceability.
      - tags: structured extraction results (see FundingTags).
      - metadata: extraction-time diagnostics (n_chunks, latency, model
        revision). Useful for logging and debugging; not part of the
        stable contract.
    """
    schema_version: str
    title: str
    body: str
    tags: FundingTags
    url: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable dict for storage / transport."""
        return asdict(self)
