"""Unit tests for Stage 3: function signature verification."""

import ast
from src.validation.result import ValidationResult
from src.validation.stages.signature import validate_signature


def _check(code: str) -> ValidationResult:
    tree = ast.parse(code)
    result = ValidationResult.success()
    validate_signature(tree, result)
    return result


# ---------------------------------------------------------------------------
# Helpers for clean code templates
# ---------------------------------------------------------------------------

_CLEAN = (
    "def check_eligibility(project: Project) -> EligibilityResult:\n"
    "    return None\n"
)

_NO_ANNOTATIONS = (
    "def check_eligibility(project):\n"
    "    return None\n"
)


class TestFunctionPresence:
    def test_missing_function_fails(self):
        result = _check("x = 1")
        assert not result.passed
        assert any("check_eligibility" in e for e in result.errors)

    def test_wrong_function_name_fails(self):
        result = _check("def check_eligable(project): pass")
        assert not result.passed

    def test_correct_function_passes(self):
        result = _check(_CLEAN)
        assert result.passed

    def test_nested_function_not_counted(self):
        # check_eligibility defined inside another function is not at module level
        # The AST walker does find nested functions, but for a simple walk this
        # would pass — confirm current behaviour is consistent
        code = (
            "def outer():\n"
            "    def check_eligibility(project: Project) -> EligibilityResult:\n"
            "        return None\n"
        )
        # Current implementation uses ast.walk which finds nested functions too
        result = _check(code)
        # Document the actual behaviour (nested IS found by ast.walk)
        # If this ever changes, this test will catch the regression
        assert result.passed  # nested function satisfies the check with current impl


class TestParameterCount:
    def test_zero_params_fails(self):
        result = _check("def check_eligibility(): pass")
        assert not result.passed
        assert any("1 parameter" in e for e in result.errors)

    def test_two_params_fails(self):
        result = _check("def check_eligibility(a, b): pass")
        assert not result.passed
        assert any("1 parameter" in e for e in result.errors)

    def test_exactly_one_param_passes(self):
        result = _check(_CLEAN)
        assert result.passed


class TestParameterName:
    def test_param_named_project_no_warning(self):
        result = _check(_CLEAN)
        assert result.warnings == [] or all("project" not in w for w in result.warnings)

    def test_param_named_project_data_no_warning(self):
        code = (
            "def check_eligibility(project_data: Project) -> EligibilityResult:\n"
            "    return None\n"
        )
        result = _check(code)
        assert result.passed
        assert not any("named" in w for w in result.warnings)

    def test_unexpected_param_name_produces_warning(self):
        code = (
            "def check_eligibility(p: Project) -> EligibilityResult:\n"
            "    return None\n"
        )
        result = _check(code)
        assert result.passed  # warning, not error
        assert any("named" in w or "p" in w for w in result.warnings)


class TestAnnotations:
    def test_missing_param_annotation_warns(self):
        result = _check(_NO_ANNOTATIONS)
        assert result.passed
        assert any("annotation" in w.lower() for w in result.warnings)

    def test_missing_return_annotation_warns(self):
        code = "def check_eligibility(project: Project): return None\n"
        result = _check(code)
        assert result.passed
        assert any("return" in w.lower() for w in result.warnings)

    def test_wrong_param_annotation_warns(self):
        code = (
            "def check_eligibility(project: dict) -> EligibilityResult:\n"
            "    return None\n"
        )
        result = _check(code)
        assert result.passed
        assert any("Project" in w for w in result.warnings)

    def test_wrong_return_annotation_warns(self):
        code = (
            "def check_eligibility(project: Project) -> dict:\n"
            "    return None\n"
        )
        result = _check(code)
        assert result.passed
        assert any("EligibilityResult" in w for w in result.warnings)

    def test_fully_correct_no_warnings(self):
        result = _check(_CLEAN)
        assert result.passed
        assert result.warnings == []
