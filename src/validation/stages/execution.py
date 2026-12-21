"""Stage 4: Execute generated code inside a sandboxed code-runner container.

Borrows a container from the shared RunnerPool (src.runner.pool) rather than
spinning up ephemeral containers. This reuses already-warm containers and
requires no direct use of the Python docker SDK in this module.

Degrades gracefully to a warning when the pool is unavailable (Docker not
installed, daemon not running, or no containers free within the timeout).
"""

from __future__ import annotations

import json
import logging
from typing import List

from models.project import Project
from src.validation.result import ValidationResult
from typing import Tuple

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_PER_PROJECT = 5.0  # seconds per test project

_SERIOUS_ERROR_PREFIXES = (
    "TypeError",
    "AttributeError",
    "ValueError",
    "KeyError",
    "IndexError",
    "ZeroDivisionError",
    "NameError",
    "ImportError",
    "RecursionError",
)


def test_execution_in_runner(
    code: str,
    test_projects: List[Tuple[str, Project]],
    result: ValidationResult,
    timeout_per_project: float = DEFAULT_TIMEOUT_PER_PROJECT,
) -> None:
    """Run generated code against test projects using a shared pool container.

    Acquires one container from the RunnerPool, execs the generated code against
    each test project via subprocess docker CLI, then releases the container.
    Results (errors / warnings) are appended to *result* in-place.
    """
    from src.runner.pool import get_pool, exec_in_container

    try:
        pool = get_pool()
    except Exception as e:
        result.add_warning(f"Runner pool unavailable, skipping sandbox execution test: {e}")
        return

    try:
        pool.ensure_pool()
    except Exception as e:
        result.add_warning(f"Could not ensure runner pool, skipping sandbox execution test: {e}")
        return

    container = pool.acquire(timeout=10.0)
    if container is None:
        result.add_error(
            "No runner container available within timeout. "
            "Sandbox execution is required — validation cannot be skipped."
        )
        return

    try:
        _run_projects(code, test_projects, container.name, timeout_per_project, result, exec_in_container)  # type: ignore[arg-type]
    finally:
        pool.release(container)


def _run_projects(
    code: str,
    test_projects: List[Tuple[str, Project]],
    container_name: str,
    timeout_per_project: float,
    result: ValidationResult,
    exec_fn,
) -> None:
    import subprocess

    for i, (label, project) in enumerate(test_projects):
        payload = json.dumps({
            "project": project.model_dump(mode="json"),
            "programs": [{"id": f"validation-test-{i}", "code": code}],
        })

        try:
            proc = exec_fn(container_name, payload, timeout_per_project)
        except subprocess.TimeoutExpired:
            result.add_error(
                f"Test case '{label}': execution timed out after {timeout_per_project}s. "
                "This indicates an infinite loop or excessive computation."
            )
            continue
        except Exception as e:
            result.add_error(f"Test case '{label}': failed to exec container: {e}")
            continue

        if proc.returncode != 0:
            result.add_error(
                f"Test case '{label}': runner exited with code {proc.returncode}. "
                f"Stderr: {proc.stderr.strip()[:300]}"
            )
            continue

        _process_output(proc.stdout, label, result)

    if result.passed:
        logger.debug("Sandbox execution passed for all %d test case(s)", len(test_projects))


def _process_output(stdout: str, label: str, result: ValidationResult) -> None:
    if not stdout or not stdout.strip():
        result.add_error(f"Test case '{label}': no output from runner.")
        return

    try:
        runner_results = json.loads(stdout)
    except json.JSONDecodeError as e:
        result.add_error(f"Test case '{label}': invalid JSON output: {e}")
        return

    if not runner_results:
        result.add_error(f"Test case '{label}': runner returned empty results.")
        return

    error_msg = (runner_results[0].get("error") or "").strip()
    if not error_msg:
        return  # clean execution

    is_serious = any(error_msg.startswith(prefix) for prefix in _SERIOUS_ERROR_PREFIXES)
    if is_serious:
        result.add_error(
            f"Test case '{label}' raised {error_msg}. "
            "Common causes: unguarded None comparison (use 'if field is not None'), "
            "date vs string comparison, undefined names (missing import)."
        )
    else:
        result.add_warning(f"Test case '{label}': {error_msg}")
