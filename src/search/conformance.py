from __future__ import annotations

import json
import logging
from typing import Dict, List, Optional
from uuid import UUID

from fastapi import HTTPException

from models.project import Project
from models.eligibility import EligibilityStatus, EligibilityResult
from src.runner.pool import get_pool, exec_in_container


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Supabase fetch
# ---------------------------------------------------------------------------
def fetch_programs_from_supabase(ids: Optional[List[str]]) -> list[dict[str, str]]:
    """Fetch program code from Supabase.

    - If ids is provided and non-empty: return rows for those IDs in the same order.
    - If ids is None or empty: return all rows (paginated).

    Returns: list of {id, code} dicts.
    Raises HTTPException on missing credentials or fetch failures.
    """
    from src.config import get_settings
    settings = get_settings()

    supabase_url = settings.get_supabase_url_for_container()
    supabase_key = settings.supabase_service_role_key

    try:
        from supabase import create_client  # lazy import

        sb = create_client(supabase_url, supabase_key)
        if ids:
            code_by_id: dict[str, str] = {}
            CHUNK = settings.supabase_fetch_chunk_size
            logger.debug("Fetching code for %d id(s) from Supabase in chunks of %d", len(ids), CHUNK)
            for i in range(0, len(ids), CHUNK):
                chunk = ids[i : i + CHUNK]
                resp = (
                    sb.table("funding_programs").select("id, code").in_("id", chunk).execute()
                )
                rows = (resp.data or []) if hasattr(resp, "data") else []
                logger.debug("Fetched %d row(s) for chunk size %d", len(rows), len(chunk))
                for r in rows:
                    code_by_id[str(r.get("id"))] = r.get("code") or ""
            programs = [{"id": i, "code": code_by_id.get(i, "")} for i in ids]
        else:
            programs = []
            PAGE = 1000
            start = 0
            logger.debug("Fetching code for ALL programs from Supabase in pages of %d", PAGE)
            while True:
                resp = (
                    sb.table("funding_programs")
                    .select("id, code")
                    .range(start, start + PAGE - 1)
                    .execute()
                )
                rows = (resp.data or []) if hasattr(resp, "data") else []
                if not rows:
                    break
                logger.debug("Fetched %d row(s) [offset=%d]", len(rows), start)
                programs.extend({"id": str(r.get("id")), "code": (r.get("code") or "")} for r in rows)
                if len(rows) < PAGE:
                    break
                start += PAGE

        missing = [p["id"] for p in programs if not p["code"]]
        if missing:
            if len(missing) <= 20:
                logger.warning("No code found for %d id(s): %s", len(missing), ", ".join(missing))
            else:
                sample = ", ".join(missing[:5])
                logger.warning("No code found for %d id(s). sample: %s ...", len(missing), sample)
        else:
            logger.debug("Code present for all fetched ids")
        return programs
    except Exception as e:
        logger.exception("Failed to fetch code from Supabase")
        raise HTTPException(status_code=500, detail=f"Failed to fetch code: {e}")


# ---------------------------------------------------------------------------
# Conformance check
# ---------------------------------------------------------------------------
def run_conformance_check(project: Project, ids: Optional[List[str]]) -> list[dict]:
    """Run DB-hosted checks by invoking the code-runner container.

    Returns a list of results from the runner. Programs without code are explicitly
    marked with NEEDS_REVIEW status and an appropriate error message.
    """
    programs = fetch_programs_from_supabase(ids)

    programs_with_code = [p for p in programs if p["code"]]
    programs_without_code = [p for p in programs if not p["code"]]

    results = []

    if programs_without_code:
        logger.info(
            "Creating explicit NEEDS_REVIEW results for %d program(s) without code",
            len(programs_without_code),
        )
        for program in programs_without_code:
            results.append({
                "id": program["id"],
                "status": "needs_review",
                "violations": [],
                "successes": [],
                "missing_fields": [],
                "unmodeled_requirements": ["Code generation pending for this program"],
                "error": "Program code not yet available",
            })

    if programs_with_code:
        payload = json.dumps({"project": project.model_dump(mode="json"), "programs": programs_with_code})

        pool = get_pool()
        pool.ensure_pool()
        c = pool.acquire()
        if not c:
            raise HTTPException(status_code=503, detail="All runner containers are busy; try again.")

        from src.config import get_settings
        settings = get_settings()

        try:
            proc = exec_in_container(c.name, payload, timeout=settings.runner_exec_timeout)

            if proc.stderr:
                logger.info("Runner stderr (%s): %s", c.name, proc.stderr.strip())

            if proc.returncode != 0:
                pool._recreate_container(c)
                raise HTTPException(status_code=500, detail=f"Runner failed: {proc.stderr}")

            try:
                runner_results = json.loads(proc.stdout) if proc.stdout and proc.stdout.strip() else []
                results.extend(runner_results)
            except json.JSONDecodeError as e:
                pool._recreate_container(c)
                raise HTTPException(status_code=500, detail=f"Invalid runner output: {e}")
        finally:
            pool.release(c)

    return results


class ConformanceEvaluator:
    """Adapter used by the search pipeline; returns structured results mapping."""

    def evaluate(self, project: Project, program_ids: List[str]) -> Dict[str, EligibilityResult]:
        if not program_ids:
            return {}
        raw = run_conformance_check(project, program_ids)
        out: Dict[str, EligibilityResult] = {}
        for item in raw:
            pid_str = str(item.get("id"))
            status_str = str(item.get("status"))
            try:
                status = EligibilityStatus(status_str)
            except Exception:
                status = EligibilityStatus.NEEDS_REVIEW
            try:
                pid = UUID(pid_str)
            except Exception:
                raise
            violations = item.get("violations") or []
            successes = item.get("successes") or []
            missing_fields = item.get("missing_fields") or []
            unmodeled = item.get("unmodeled_requirements") or []
            error_msg = (item.get("error") or "").strip() or None
            if error_msg and status == EligibilityStatus.ELIGIBLE and not violations:
                status = EligibilityStatus.NEEDS_REVIEW
            result = EligibilityResult(
                id=pid,  # type: ignore[arg-type]
                status=status,
                violations=violations,
                successes=successes,
                missing_fields=missing_fields,
                unmodeled_requirements=unmodeled,
                error=error_msg,
            )
            out[str(pid)] = result
        return out
