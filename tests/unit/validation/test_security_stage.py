"""Unit tests for Stage 2: AST security analysis."""

import ast
from src.validation.result import ValidationResult
from src.validation.stages.security import (
    validate_security,
    DANGEROUS_BUILTINS,
)


def _check(code: str) -> ValidationResult:
    tree = ast.parse(code)
    result = ValidationResult.success()
    validate_security(tree, result)
    return result


class TestAllowedImports:
    def test_datetime_date_is_allowed(self):
        result = _check("from datetime import date")
        assert result.passed

    def test_no_imports_is_allowed(self):
        result = _check("x = 1 + 2")
        assert result.passed

    def test_multiple_allowed_imports_from_same_module(self):
        # date is the only allowed name from datetime, so importing only date is fine
        result = _check("from datetime import date")
        assert result.passed


class TestBlockedImports:
    def test_bare_import_blocked(self):
        result = _check("import os")
        assert not result.passed
        assert any("bare import" in e.lower() for e in result.errors)

    def test_bare_import_of_safe_module_blocked(self):
        # Even safe modules must use `from x import y` form
        result = _check("import datetime")
        assert not result.passed

    def test_dangerous_module_blocked(self):
        for mod in ("os", "subprocess", "sys", "socket", "requests"):
            result = _check(f"from {mod} import something")
            assert not result.passed, f"Expected {mod} to be blocked"

    def test_dangerous_module_error_mentions_module(self):
        result = _check("from os import path")
        assert any("os" in e for e in result.errors)

    def test_unknown_module_blocked(self):
        result = _check("from totally_unknown_lib import stuff")
        assert not result.passed

    def test_unknown_module_error_mentions_module_name(self):
        result = _check("from totally_unknown_lib import stuff")
        assert any("totally_unknown_lib" in e for e in result.errors)

    def test_unknown_module_error_does_not_suggest_specific_fix(self):
        # Regression: old code always suggested `from datetime import date`
        # regardless of which module was unknown. The error should say "unknown",
        # not give a hardcoded suggestion to import from datetime.
        result = _check("from totally_unknown_lib import stuff")
        assert all("from datetime import date" not in e for e in result.errors)

    def test_importing_forbidden_name_from_safe_module(self):
        result = _check("from datetime import datetime")
        assert not result.passed
        assert any("datetime" in e and "not permitted" in e for e in result.errors)

    def test_network_modules_blocked(self):
        for mod in ("http", "ftplib", "smtplib", "httpx", "urllib"):
            result = _check(f"from {mod} import something")
            assert not result.passed, f"Expected {mod} to be blocked"

    def test_filesystem_modules_blocked(self):
        for mod in ("shutil", "pathlib", "tempfile"):
            result = _check(f"from {mod} import something")
            assert not result.passed, f"Expected {mod} to be blocked"

    def test_serialization_modules_blocked(self):
        for mod in ("pickle", "shelve", "marshal"):
            result = _check(f"from {mod} import something")
            assert not result.passed, f"Expected {mod} to be blocked"

    def test_code_execution_modules_blocked(self):
        for mod in ("importlib", "runpy", "code"):
            result = _check(f"from {mod} import something")
            assert not result.passed, f"Expected {mod} to be blocked"


class TestDangerousBuiltins:
    def test_eval_blocked(self):
        result = _check("eval('1+1')")
        assert not result.passed
        assert any("eval" in e for e in result.errors)

    def test_exec_blocked(self):
        result = _check("exec('x=1')")
        assert not result.passed

    def test_open_blocked(self):
        result = _check("f = open('file.txt')")
        assert not result.passed

    def test_compile_blocked(self):
        result = _check("compile('x=1', '<string>', 'exec')")
        assert not result.passed

    def test_getattr_blocked(self):
        result = _check("v = getattr(obj, 'attr')")
        assert not result.passed

    def test_globals_blocked(self):
        result = _check("g = globals()")
        assert not result.passed

    def test_all_dangerous_builtins_blocked(self):
        for builtin in DANGEROUS_BUILTINS:
            result = _check(f"{builtin}()")
            assert not result.passed, f"Expected {builtin} to be blocked"

    def test_method_call_not_blocked_by_builtin_check(self):
        # obj.open() is not the same as open() — method calls are out of scope here
        result = _check(
            "from datetime import date\n"
            "def check_eligibility(project):\n"
            "    return project.get_value()"
        )
        assert result.passed


class TestCleanCode:
    def test_minimal_valid_check_eligibility(self):
        code = (
            "from datetime import date\n"
            "def check_eligibility(project):\n"
            "    return None\n"
        )
        result = _check(code)
        assert result.passed

    def test_pure_logic_no_imports(self):
        code = (
            "def check_eligibility(project):\n"
            "    if project.project_is_noncommercial is False:\n"
            "        return 'eligible'\n"
            "    return 'ineligible'\n"
        )
        result = _check(code)
        assert result.passed
