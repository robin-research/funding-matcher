"""Funding-program tag extraction with GLiNER2 (entity tags + theme classification).

Public API:
    from outbox_worker.funding_extraction import FundingExtractor

See docs/program-tagging.md for the design: taxonomy, thresholds and chunking.
"""

from .contract import (
    ClassificationLabel,
    EntitySpan,
    FundingExtractionResult,
    FundingTags,
)
from .extractor import FundingExtractor

__all__ = [
    "ClassificationLabel",
    "EntitySpan",
    "FundingExtractionResult",
    "FundingExtractor",
    "FundingTags",
]
