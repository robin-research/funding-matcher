"""Unit tests for ValidationResult."""

from src.validation.result import ValidationResult


class TestValidationResultPassed:
    def test_success_factory_passes(self):
        r = ValidationResult.success()
        assert r.passed is True

    def test_failure_factory_fails(self):
        r = ValidationResult.failure("some error")
        assert r.passed is False

    def test_passed_is_derived_from_errors(self):
        r = ValidationResult.success()
        assert r.passed is True
        r.add_error("oops")
        assert r.passed is False

    def test_warnings_do_not_affect_passed(self):
        r = ValidationResult.success()
        r.add_warning("just a warning")
        assert r.passed is True

    def test_multiple_errors(self):
        r = ValidationResult.failure("e1", "e2", "e3")
        assert r.passed is False
        assert len(r.errors) == 3


class TestValidationResultMutations:
    def test_add_error_appends(self):
        r = ValidationResult.success()
        r.add_error("bad thing")
        assert "bad thing" in r.errors

    def test_add_warning_appends(self):
        r = ValidationResult.success()
        r.add_warning("hmm")
        assert "hmm" in r.warnings

    def test_errors_are_independent_between_instances(self):
        a = ValidationResult.success()
        b = ValidationResult.success()
        a.add_error("only in a")
        assert b.errors == []


class TestValidationResultStr:
    def test_str_passed(self):
        assert "passed" in str(ValidationResult.success())

    def test_str_passed_with_warnings(self):
        r = ValidationResult.success()
        r.add_warning("w")
        s = str(r)
        assert "passed" in s
        assert "warning" in s

    def test_str_failed(self):
        r = ValidationResult.failure("e")
        assert "failed" in str(r)
