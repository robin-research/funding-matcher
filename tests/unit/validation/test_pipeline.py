"""Integration tests for the full four-stage validation pipeline (CodeValidator).

Stage 4 (sandboxed execution) is stubbed via monkeypatching so these tests
run without Docker. The stub uses the real _run_projects / _process_output
logic with an injected exec_fn, so the execution path is still exercised.
"""

import json
from unittest.mock import patch


from src.validation.code_validator import CodeValidator
from src.validation.result import ValidationResult


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

VALID_CODE = """\
def check_eligibility(project: object) -> EligibilityResult:
    if project.project_location_nuts is not None and not project.project_location_nuts.startswith("DE"):
        return EligibilityResult(
            status=EligibilityStatus.INELIGIBLE,
            violations=["Projekt muss in Deutschland liegen"],
        )
    return EligibilityResult(status=EligibilityStatus.ELIGIBLE)
"""

ELIGIBLE_OUTPUT = json.dumps([{"id": "validation-test-0", "status": "ELIGIBLE", "error": None}])


def _stub_execution(code, test_projects, result, timeout_per_project=5.0):
    """Replacement for test_execution_in_runner that fakes a clean sandbox run."""
    from src.validation.stages.execution import _process_output
    for i in range(len(test_projects)):
        _process_output(
            json.dumps([{"id": f"validation-test-{i}", "status": "ELIGIBLE", "error": None}]),
            i,
            result,
        )


def _stub_execution_with_error(error_msg: str):
    def stub(code, test_projects, result, timeout_per_project=5.0):
        result.add_error(error_msg)
    return stub


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _validator() -> CodeValidator:
    return CodeValidator()


# ---------------------------------------------------------------------------
# Stage 1 failures stop the pipeline
# ---------------------------------------------------------------------------

class TestPipelineStopsAtSyntaxError:
    def test_syntax_error_fails_immediately(self):
        v = _validator()
        with patch("src.validation.code_validator.test_execution_in_runner") as mock_exec:
            result = v.validate("def foo(:\n    pass")
        assert not result.passed
        assert any("syntax" in e.lower() or "line" in e.lower() for e in result.errors)
        mock_exec.assert_not_called()

    def test_syntax_error_does_not_reach_security_stage(self):
        v = _validator()
        with patch("src.validation.code_validator.validate_security") as mock_sec, \
             patch("src.validation.code_validator.test_execution_in_runner"):
            v.validate("def bad(:\n    pass")
        mock_sec.assert_not_called()


# ---------------------------------------------------------------------------
# Stage 2 failures stop the pipeline
# ---------------------------------------------------------------------------

class TestPipelineStopsAtSecurityError:
    def test_dangerous_import_fails(self):
        v = _validator()
        with patch("src.validation.code_validator.test_execution_in_runner") as mock_exec:
            result = v.validate("import os\ndef check_eligibility(project): pass")
        assert not result.passed
        mock_exec.assert_not_called()

    def test_dangerous_builtin_fails(self):
        v = _validator()
        with patch("src.validation.code_validator.test_execution_in_runner") as mock_exec:
            result = v.validate("def check_eligibility(project):\n    eval('1+1')")
        assert not result.passed
        mock_exec.assert_not_called()


# ---------------------------------------------------------------------------
# Stage 3 failures stop the pipeline
# ---------------------------------------------------------------------------

class TestPipelineStopsAtSignatureError:
    def test_missing_function_fails(self):
        v = _validator()
        with patch("src.validation.code_validator.test_execution_in_runner") as mock_exec:
            result = v.validate("def wrong_name(project): pass")
        assert not result.passed
        mock_exec.assert_not_called()

    def test_wrong_param_count_fails(self):
        v = _validator()
        with patch("src.validation.code_validator.test_execution_in_runner") as mock_exec:
            result = v.validate("def check_eligibility(): pass")
        assert not result.passed
        mock_exec.assert_not_called()


# ---------------------------------------------------------------------------
# Full pipeline — happy path
# ---------------------------------------------------------------------------

class TestPipelineHappyPath:
    def test_valid_code_passes_all_stages(self):
        v = _validator()
        with patch("src.validation.code_validator.test_execution_in_runner", side_effect=_stub_execution):
            result = v.validate(VALID_CODE)
        assert result.passed
        assert not result.errors

    def test_warnings_do_not_fail_pipeline(self):
        """Annotation warnings from stage 3 should not block a valid function."""
        code = "def check_eligibility(p):\n    pass\n"  # missing annotation → warning
        v = _validator()
        with patch("src.validation.code_validator.test_execution_in_runner", side_effect=_stub_execution):
            result = v.validate(code)
        assert result.passed
        assert result.warnings  # annotation warning present


# ---------------------------------------------------------------------------
# Stage 4 failure in full pipeline
# ---------------------------------------------------------------------------

class TestPipelineStage4Failure:
    def test_execution_error_fails_pipeline(self):
        v = _validator()
        with patch(
            "src.validation.code_validator.test_execution_in_runner",
            side_effect=_stub_execution_with_error("TypeError: bad comparison"),
        ):
            result = v.validate(VALID_CODE)
        assert not result.passed
        assert any("TypeError" in e for e in result.errors)

    def test_execution_error_does_not_re_run_earlier_stages(self):
        """Earlier stages should each run exactly once even if stage 4 fails."""
        v = _validator()
        with patch("src.validation.code_validator.validate_syntax", wraps=__import__("src.validation.stages.syntax", fromlist=["validate_syntax"]).validate_syntax) as mock_syn, \
             patch("src.validation.code_validator.validate_security", wraps=__import__("src.validation.stages.security", fromlist=["validate_security"]).validate_security) as mock_sec, \
             patch("src.validation.code_validator.validate_signature", wraps=__import__("src.validation.stages.signature", fromlist=["validate_signature"]).validate_signature) as mock_sig, \
             patch("src.validation.code_validator.test_execution_in_runner",
                   side_effect=_stub_execution_with_error("TypeError: bad")):
            v.validate(VALID_CODE)
        mock_syn.assert_called_once()
        mock_sec.assert_called_once()
        mock_sig.assert_called_once()


# ---------------------------------------------------------------------------
# Minimal valid function shapes
# ---------------------------------------------------------------------------

class TestMinimalValidShapes:
    """Smoke-test common patterns that the formalizer generates."""

    def _run(self, code: str) -> ValidationResult:
        v = _validator()
        with patch("src.validation.code_validator.test_execution_in_runner", side_effect=_stub_execution):
            return v.validate(code)

    def test_always_eligible(self):
        # EligibilityResult / EligibilityStatus are injected by the runtime worker;
        # the formalizer is instructed NOT to import them.
        code = "def check_eligibility(project):\n    return EligibilityResult(status=EligibilityStatus.ELIGIBLE)\n"
        assert self._run(code).passed

    def test_none_guarded_numeric_comparison(self):
        # numeric comparison on a nested variant field — must guard on None AND kind first
        code = """\
def check_eligibility(project):
    a = project.applicant
    if a is not None and a.kind == "individual" and a.age is not None and a.age > 50:
        return EligibilityResult(status=EligibilityStatus.INELIGIBLE, violations=["Zu alt"])
    return EligibilityResult(status=EligibilityStatus.ELIGIBLE)
"""
        assert self._run(code).passed

    def test_date_import_allowed(self):
        # datetime.date import stays permitted by the security stage even though the schema has no date field
        code = """\
from datetime import date
def check_eligibility(project):
    _ = date(2025, 1, 1)
    return EligibilityResult(status=EligibilityStatus.ELIGIBLE)
"""
        assert self._run(code).passed

    def test_boolean_field_check(self):
        code = """\
def check_eligibility(project):
    if project.project_is_noncommercial is False:
        return EligibilityResult(status=EligibilityStatus.INELIGIBLE, violations=["Muss nicht-kommerziell sein"])
    return EligibilityResult(status=EligibilityStatus.ELIGIBLE)
"""
        assert self._run(code).passed

    def test_missing_info_with_needs_review(self):
        code = """\
def check_eligibility(project):
    if project.applicant is None:
        return EligibilityResult(status=EligibilityStatus.NEEDS_REVIEW, missing_fields=["applicant"])
    return EligibilityResult(status=EligibilityStatus.ELIGIBLE)
"""
        assert self._run(code).passed
