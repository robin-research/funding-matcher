"""Shared Project fixtures for validation testing.

Used by both the CodeValidator's execution stage and the pytest unit-test suite, so both always test
generated `check_eligibility` code against the same representative inputs.

These cover the cases most likely to surface runtime errors in generated code:
  - None fields, and especially a None `applicant` (unguarded `project.applicant.kind` crashes)
  - Each applicant variant (individual/organization/informal) — so code that reads a variant-specific
    field (`.age` on an org, `.legal_form` on an individual) without guarding on `.kind` fails here
  - Project-level booleans and NUTS location strings
"""

from __future__ import annotations

from typing import List, Tuple

from models.project import Applicant, Project


def make_validation_projects() -> List[Tuple[str, Project]]:
    """Return labelled Project instances for validation testing.

    Each entry is (label, project) so execution error messages can name the fixture that triggered
    the failure, giving the repair LLM actionable context.
    """
    return [
        # 1. All-None, applicant None — the most critical: catches unguarded `applicant.<field>` access
        ("all fields None (applicant None)", Project()),

        # 2. Individual applicant — code should guard on kind before using `.age`
        ("individual applicant (age=25)", Project(applicant=Applicant(kind="individual", age=25))),

        # 3. Organization, gemeinnütziger e.V. in Bayern, not started, non-commercial project
        (
            "org e.V. gemeinnützig, DE212, not started, noncommercial",
            Project(
                project_location_nuts="DE212",
                project_has_started=False,
                project_is_noncommercial=True,
                applicant=Applicant(kind="organization", legal_form="eingetragener_verein", is_gemeinnuetzig=True),
            ),
        ),

        # 4. Organization, commercial, not gemeinnützig — the negative branch of the org checks
        (
            "org unternehmen, not gemeinnützig",
            Project(applicant=Applicant(kind="organization", legal_form="unternehmen", is_gemeinnuetzig=False)),
        ),

        # 5. Informal initiative + location only — kind set, no legal_form / no age
        (
            "informal initiative, location only (DE)",
            Project(project_location_nuts="DE", applicant=Applicant(kind="informal_initiative")),
        ),

        # 6. Project-level fields only, applicant None — booleans + NUTS without an applicant
        (
            "project fields only (has_started=True, noncommercial=False), applicant None",
            Project(project_has_started=True, project_is_noncommercial=False),
        ),
    ]
