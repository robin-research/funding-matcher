"""Stage 3: Function signature verification."""

from __future__ import annotations

import ast
import logging

from src.validation.result import ValidationResult

logger = logging.getLogger(__name__)

_EXPECTED_FUNCTION = "check_eligibility"
_EXPECTED_PARAM_NAMES = {"project", "project_data"}


def validate_signature(tree: ast.Module, result: ValidationResult) -> None:
    """Verify that check_eligibility exists with the correct signature."""
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
    }

    if not tree.body:
        result.add_error(
            "Generated code is empty. Provide the complete 'check_eligibility' function — "
            "do not submit an empty string or a JSON/Markdown wrapper."
        )
        return

    func = functions.get(_EXPECTED_FUNCTION)
    if not func:
        result.add_error(
            f"Required function '{_EXPECTED_FUNCTION}' not found. "
            "Generated code must define this function at module level."
        )
        return

    args = func.args
    if len(args.args) != 1:
        result.add_error(
            f"'{_EXPECTED_FUNCTION}' must take exactly 1 parameter, "
            f"but found {len(args.args)}."
        )
        return

    param = args.args[0]
    if param.arg not in _EXPECTED_PARAM_NAMES:
        result.add_warning(
            f"Parameter is named '{param.arg}', expected 'project'."
        )

    if not param.annotation:
        result.add_warning("Parameter should have type annotation: project: Project")
    elif isinstance(param.annotation, ast.Name) and param.annotation.id != "Project":
        result.add_warning(
            f"Parameter annotation is '{param.annotation.id}', expected 'Project'."
        )

    if not func.returns:
        result.add_warning("Function should declare return type: -> EligibilityResult")
    elif (
        isinstance(func.returns, ast.Name)
        and func.returns.id != "EligibilityResult"
    ):
        result.add_warning(
            f"Return type annotation is '{func.returns.id}', expected 'EligibilityResult'."
        )

    if result.passed:
        logger.debug("Signature validation passed")
