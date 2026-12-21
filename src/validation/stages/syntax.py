"""Stage 1: Syntax validation via ast.parse."""

from __future__ import annotations

import ast
import logging

from src.validation.result import ValidationResult

logger = logging.getLogger(__name__)


def validate_syntax(code: str, result: ValidationResult) -> ast.Module | None:
    """Parse code as valid Python AST.

    Returns the parsed module on success, None on failure (result is updated).
    """
    try:
        tree = ast.parse(code)
        logger.debug("Syntax validation passed")
        return tree
    except SyntaxError as e:
        msg = f"Syntax error at line {e.lineno}: {e.msg}"
        if e.lineno == 1:
            msg += (
                " — line 1 errors usually mean the code string starts with a quote "
                "or backtick (JSON/Markdown wrapping artifact). "
                "The code must begin directly with an import statement or 'def check_eligibility'."
            )
        result.add_error(msg)
        logger.warning("Syntax validation failed: %s", e)
        return None
    except Exception as e:
        result.add_error(f"Failed to parse code: {e}")
        logger.warning("Code parsing failed: %s", e)
        return None
