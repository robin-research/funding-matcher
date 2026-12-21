"""ValidationResult — outcome of the code validation pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List


@dataclass
class ValidationResult:
    """Result of code validation.

    `passed` is a derived property: True iff `errors` is empty.
    This prevents the inconsistency of `passed=True` coexisting with non-empty
    errors that was possible when `passed` was a manually managed field.
    """

    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.errors

    def add_error(self, error: str) -> None:
        self.errors.append(error)

    def add_warning(self, warning: str) -> None:
        self.warnings.append(warning)

    @classmethod
    def success(cls) -> ValidationResult:
        return cls()

    @classmethod
    def failure(cls, *errors: str) -> ValidationResult:
        return cls(errors=list(errors))

    def __str__(self) -> str:
        if self.passed:
            msg = "Validation passed"
            if self.warnings:
                msg += f" with {len(self.warnings)} warning(s)"
            return msg
        return f"Validation failed with {len(self.errors)} error(s)"
