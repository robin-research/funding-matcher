"""Unit tests for Stage 1: syntax validation."""

import ast
from src.validation.result import ValidationResult
from src.validation.stages.syntax import validate_syntax


def _parse(code: str) -> tuple[ast.Module | None, ValidationResult]:
    result = ValidationResult.success()
    tree = validate_syntax(code, result)
    return tree, result


class TestValidSyntax:
    def test_empty_string_is_valid(self):
        tree, result = _parse("")
        assert result.passed
        assert isinstance(tree, ast.Module)

    def test_simple_function_is_valid(self):
        code = "def foo(): pass"
        tree, result = _parse(code)
        assert result.passed
        assert isinstance(tree, ast.Module)

    def test_returns_module_node(self):
        tree, result = _parse("x = 1")
        assert isinstance(tree, ast.Module)

    def test_no_errors_on_success(self):
        _, result = _parse("x = 1 + 2")
        assert result.errors == []


class TestInvalidSyntax:
    def test_missing_colon_fails(self):
        _, result = _parse("def foo()\n    pass")
        assert not result.passed
        assert len(result.errors) == 1

    def test_unmatched_paren_fails(self):
        _, result = _parse("x = (1 + 2")
        assert not result.passed

    def test_returns_none_on_syntax_error(self):
        tree, _ = _parse("def :(")
        assert tree is None

    def test_error_message_contains_line_number(self):
        _, result = _parse("x = 1\ndef foo(\n    pass")
        assert not result.passed
        assert any("line" in e.lower() or e[0].isdigit() for e in result.errors)

    def test_indentation_error_fails(self):
        _, result = _parse("if True:\npass")
        assert not result.passed
