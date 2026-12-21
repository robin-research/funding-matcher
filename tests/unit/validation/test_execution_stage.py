"""Unit tests for Stage 4: sandboxed execution output processing.

_run_projects and _process_output are pure Python (exec_fn is injected),
so these tests run without Docker.
"""

import json
import subprocess
from unittest.mock import MagicMock


from models.project import Project
from src.validation.result import ValidationResult
from src.validation.stages.execution import _process_output, _run_projects


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _result() -> ValidationResult:
    return ValidationResult.success()


def _make_exec_fn(stdout: str = "", returncode: int = 0, stderr: str = "", timeout: bool = False):
    """Return a mock exec_fn that simulates a container response."""
    def exec_fn(container_name, payload, timeout_per_project):
        if timeout:
            raise subprocess.TimeoutExpired(cmd="docker exec", timeout=timeout_per_project)
        proc = MagicMock()
        proc.returncode = returncode
        proc.stdout = stdout
        proc.stderr = stderr
        return proc
    return exec_fn


def _eligible_output(program_id: str = "test") -> str:
    return json.dumps([{"id": program_id, "status": "ELIGIBLE", "error": None}])


def _ineligible_output(program_id: str = "test") -> str:
    return json.dumps([{"id": program_id, "status": "INELIGIBLE", "error": None}])


def _error_output(msg: str, program_id: str = "test") -> str:
    return json.dumps([{"id": program_id, "status": "INELIGIBLE", "error": msg}])


SINGLE_PROJECT = [("test project", Project())]


# ---------------------------------------------------------------------------
# _process_output
# ---------------------------------------------------------------------------

class TestProcessOutputClean:
    def test_eligible_result_produces_no_errors(self):
        r = _result()
        _process_output(_eligible_output(), 0, r)
        assert r.passed

    def test_ineligible_result_produces_no_errors(self):
        r = _result()
        _process_output(_ineligible_output(), 0, r)
        assert r.passed

    def test_empty_error_field_is_clean(self):
        r = _result()
        _process_output(json.dumps([{"id": "x", "status": "ELIGIBLE", "error": ""}]), 0, r)
        assert r.passed

    def test_whitespace_only_error_field_is_clean(self):
        r = _result()
        _process_output(json.dumps([{"id": "x", "status": "ELIGIBLE", "error": "   "}]), 0, r)
        assert r.passed


class TestProcessOutputErrors:
    def test_empty_stdout_is_an_error(self):
        r = _result()
        _process_output("", 0, r)
        assert not r.passed

    def test_whitespace_stdout_is_an_error(self):
        r = _result()
        _process_output("   \n", 0, r)
        assert not r.passed

    def test_invalid_json_is_an_error(self):
        r = _result()
        _process_output("not json", 0, r)
        assert not r.passed

    def test_empty_list_is_an_error(self):
        r = _result()
        _process_output("[]", 0, r)
        assert not r.passed

    def test_serious_error_type_error_is_an_error(self):
        r = _result()
        _process_output(_error_output("TypeError: '<' not supported between 'NoneType' and 'int'"), 0, r)
        assert not r.passed

    def test_serious_error_attribute_error_is_an_error(self):
        r = _result()
        _process_output(_error_output("AttributeError: 'NoneType' object has no attribute 'year'"), 0, r)
        assert not r.passed

    def test_serious_error_name_error_is_an_error(self):
        r = _result()
        _process_output(_error_output("NameError: name 'EligibilityStatus' is not defined"), 0, r)
        assert not r.passed

    def test_serious_error_import_error_is_an_error(self):
        r = _result()
        _process_output(_error_output("ImportError: cannot import name 'date' from 'datetime'"), 0, r)
        assert not r.passed

    def test_serious_error_message_contains_hint(self):
        r = _result()
        _process_output(_error_output("TypeError: bad comparison"), 0, r)
        assert any("None" in e or "unguarded" in e or "TypeError" in e for e in r.errors)

    def test_non_serious_error_is_a_warning_not_error(self):
        r = _result()
        _process_output(_error_output("Unmodeled requirement: applicant must be EU-based"), 0, r)
        assert r.passed  # warnings don't fail
        assert r.warnings


class TestProcessOutputIndex:
    def test_error_message_contains_project_index(self):
        r = _result()
        _process_output("", 3, r)
        assert any("3" in e for e in r.errors)


# ---------------------------------------------------------------------------
# _run_projects
# ---------------------------------------------------------------------------

class TestRunProjectsSuccess:
    def test_clean_run_passes(self):
        r = _result()
        _run_projects(
            code="",
            test_projects=SINGLE_PROJECT,
            container_name="fake",
            timeout_per_project=5.0,
            result=r,
            exec_fn=_make_exec_fn(stdout=_eligible_output()),
        )
        assert r.passed

    def test_multiple_projects_all_pass(self):
        r = _result()
        projects = [("project 0", Project()), ("project 1", Project(project_location_nuts="DE2"))]
        _run_projects(
            code="",
            test_projects=projects,
            container_name="fake",
            timeout_per_project=5.0,
            result=r,
            exec_fn=_make_exec_fn(stdout=_eligible_output()),
        )
        assert r.passed


class TestRunProjectsFailures:
    def test_nonzero_exit_code_is_an_error(self):
        r = _result()
        _run_projects(
            code="",
            test_projects=SINGLE_PROJECT,
            container_name="fake",
            timeout_per_project=5.0,
            result=r,
            exec_fn=_make_exec_fn(returncode=1, stderr="crash"),
        )
        assert not r.passed

    def test_timeout_is_an_error(self):
        r = _result()
        _run_projects(
            code="",
            test_projects=SINGLE_PROJECT,
            container_name="fake",
            timeout_per_project=5.0,
            result=r,
            exec_fn=_make_exec_fn(timeout=True),
        )
        assert not r.passed
        assert any("timed out" in e or "timeout" in e.lower() for e in r.errors)

    def test_exec_exception_is_an_error(self):
        def bad_exec(container_name, payload, timeout_per_project):
            raise OSError("container gone")
        r = _result()
        _run_projects(
            code="",
            test_projects=SINGLE_PROJECT,
            container_name="fake",
            timeout_per_project=5.0,
            result=r,
            exec_fn=bad_exec,
        )
        assert not r.passed

    def test_continues_after_one_project_timeout(self):
        """A timeout on one project should not abort the remaining projects."""
        call_count = 0

        def flaky_exec(container_name, payload, timeout_per_project):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise subprocess.TimeoutExpired(cmd="docker exec", timeout=timeout_per_project)
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = _eligible_output()
            proc.stderr = ""
            return proc

        r = _result()
        projects = [("project 0", Project()), ("project 1", Project(project_location_nuts="DE2"))]
        _run_projects(
            code="",
            test_projects=projects,
            container_name="fake",
            timeout_per_project=5.0,
            result=r,
            exec_fn=flaky_exec,
        )
        assert call_count == 2  # both projects attempted
        assert not r.passed     # first project timed out → error

    def test_serious_error_in_output_propagates(self):
        r = _result()
        _run_projects(
            code="",
            test_projects=SINGLE_PROJECT,
            container_name="fake",
            timeout_per_project=5.0,
            result=r,
            exec_fn=_make_exec_fn(stdout=_error_output("TypeError: bad comparison")),
        )
        assert not r.passed

    def test_payload_contains_project_data(self):
        """Verify the payload sent to exec_fn is valid JSON with expected keys."""
        captured = {}

        def capturing_exec(container_name, payload, timeout_per_project):
            captured["payload"] = json.loads(payload)
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = _eligible_output()
            proc.stderr = ""
            return proc

        project = Project(project_location_nuts="DE21K")
        _run_projects(
            code="def check_eligibility(project): pass",
            test_projects=[("test project", project)],
            container_name="fake",
            timeout_per_project=5.0,
            result=_result(),
            exec_fn=capturing_exec,
        )
        assert "project" in captured["payload"]
        assert "programs" in captured["payload"]
        assert captured["payload"]["programs"][0]["code"] == "def check_eligibility(project): pass"
