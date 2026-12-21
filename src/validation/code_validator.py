"""Orchestrates the four-stage validation pipeline for formalizer-generated code."""

from __future__ import annotations

import logging

from src.validation.result import ValidationResult
from src.validation.fixtures import make_validation_projects
from src.validation.stages.syntax import validate_syntax
from src.validation.stages.security import validate_security
from src.validation.stages.signature import validate_signature
from src.validation.stages.execution import (
    test_execution_in_runner,
    DEFAULT_TIMEOUT_PER_PROJECT,
)

logger = logging.getLogger(__name__)


class CodeValidator:
    """Validates formalizer-generated code through a four-stage pipeline.

    Stages (each runs only if the previous passed):
        1. Syntax    — ast.parse
        2. Security  — AST allowlist (imports, builtins)
        3. Signature — check_eligibility function shape
        4. Execution — sandboxed run in an ephemeral code-runner container

    Stage 4 degrades gracefully to a warning when Docker is unavailable
    (e.g. pure unit-test environments).
    """

    def __init__(
        self,
        execution_timeout_per_project: float = DEFAULT_TIMEOUT_PER_PROJECT,
    ) -> None:
        self._execution_timeout = execution_timeout_per_project
        self._test_projects = make_validation_projects()

    def validate(self, code: str) -> ValidationResult:
        result = ValidationResult.success()

        # Stage 1: syntax
        tree = validate_syntax(code, result)
        if not result.passed:
            return result

        # Stage 2: security
        validate_security(tree, result)
        if not result.passed:
            return result

        # Stage 3: signature
        validate_signature(tree, result)
        if not result.passed:
            return result

        # Stage 4: sandboxed execution in code-runner container
        test_execution_in_runner(
            code,
            self._test_projects,
            result,
            timeout_per_project=self._execution_timeout,
        )

        return result
