"""Canonical eligibility domain models.

This module is the single source of truth for:
  * EligibilityStatus / LegalStatus enums
  * EligibilityResult structure

Context-specific prompt guidance is stored in json_schema_extra under the
key "prompt" with subkeys (e.g., "formalizer", "extractor"). The base
Field.description remains neutral and domain-descriptive.
"""
from __future__ import annotations

from enum import Enum
from typing import List
from pydantic import BaseModel, Field

SCHEMA_VERSION = "1.0.0"

class EligibilityStatus(str, Enum):
    """Possible outcomes of eligibility evaluation."""
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    NEEDS_REVIEW = "needs_review"

class EligibilityResult(BaseModel):
    """Structured evaluation outcome for a program.

    Semantics:
      - violations: unmet requirement sentences (user-facing).
      - successes: satisfied requirement sentences (user-facing) for checks actually evaluated.
      - missing_fields: optional Project fields that were None and skipped.
      - unmodeled_requirements: rule concepts not expressible via the current Project schema.

    Status derivation rule (enforced by generator logic):
      - if violations: INELIGIBLE
      - elif missing_fields or unmodeled_requirements: NEEDS_REVIEW
      - else: ELIGIBLE
    """
    status: EligibilityStatus = Field(description="Final eligibility status after evaluating all conditions.")
    violations: List[str] = Field(default_factory=list, description="User-facing sentences describing unmet requirements.")
    successes: List[str] = Field(default_factory=list, description="User-facing sentences confirming satisfied requirements actually evaluated.")
    missing_fields: List[str] = Field(default_factory=list, description="Optional Project field names that were None and skipped.")
    unmodeled_requirements: List[str] = Field(default_factory=list, description="User-facing sentences for concepts not represented in the Project schema.")
    schema_version: str = Field(default=SCHEMA_VERSION, description="Version of the eligibility schema for drift detection.")
    error: str | None = Field(default=None, description="Execution or evaluation error message (if the rule failed to run or produced invalid output). Empty if evaluation succeeded.")

    def summary(self) -> str:
        if self.status == EligibilityStatus.INELIGIBLE:
            return f"INELIGIBLE: {self.violations[0] if self.violations else 'unspecified'}"
        if self.status == EligibilityStatus.NEEDS_REVIEW:
            parts: List[str] = []
            if self.missing_fields:
                parts.append(f"missing: {', '.join(self.missing_fields)}")
            if self.unmodeled_requirements:
                parts.append(f"unmodeled: {', '.join(self.unmodeled_requirements)}")
            return f"NEEDS_REVIEW: {'; '.join(parts) if parts else 'unspecified'}"
        return "ELIGIBLE"

__all__ = [
    "SCHEMA_VERSION",
    "EligibilityStatus",
    "EligibilityResult",
]
