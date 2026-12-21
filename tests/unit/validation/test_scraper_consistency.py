"""Scraper output-consistency pass (src/assistants/scraper/consistency.py).

The rescraper enforces its invariants in code (apply_rescrape downgrades an `updated` that would
apply nothing, blanks an empty description, keeps a reference floor). These are the scraper's
equivalent: corrections are always DOWNWARD and always leave a trace in `notes`, so a model that
overstates its own result can't land an unusable row.
"""

from __future__ import annotations

import pytest

from src.assistants.scraper import consistency
from src.assistants.scraper.schema import EmitPrograms, ScrapedProgram, SourceRef

_SRC = SourceRef(title="Programmseite", url="https://x.test/p", type="html")
_GOOD_DESC = "## Kurzbeschreibung\nGefördert werden Vereine im Landkreis."


def _prog(**over) -> ScrapedProgram:
    base = dict(name="Programm A", organization="Stiftung X", description=_GOOD_DESC,
                sources=[_SRC], status="ok", confidence="high", notes="")
    base.update(over)
    return ScrapedProgram(**base)


def test_clean_program_is_left_alone():
    p = _prog()
    assert consistency.check_program(p) == []
    assert p.status == "ok" and p.confidence == "high" and p.notes == ""


def test_success_status_with_empty_description_becomes_needs_human():
    p = _prog(description="   ")
    consistency.check_program(p)
    assert p.status == "needs_human"          # not silently served as ok
    assert p.confidence == "low"              # …and the confidence can't outrank it
    assert "Beschreibung leer" in p.notes


def test_ok_without_the_mandatory_heading_is_downgraded_to_partial():
    p = _prog(description="Gefördert werden Vereine.")   # no `## Kurzbeschreibung`
    consistency.check_program(p)
    assert p.status == "partial" and p.confidence == "medium"
    assert "Kurzbeschreibung" in p.notes


def test_blank_identity_fields_escalate_and_are_filled():
    p = _prog(organization="  ")
    consistency.check_program(p)
    assert p.status == "needs_human" and p.organization == "(unbekannt)"
    assert "Fördergeber" in p.notes


def test_blank_name_escalates_because_the_id_is_uuidv5_of_url_and_name():
    p = _prog(name="")
    consistency.check_program(p)
    assert p.status == "needs_human" and p.name == "(unbekannt)"


def test_duplicate_sources_are_deduped_keeping_the_ranking():
    dup = SourceRef(title="Nochmal", url="https://X.test/p/", type="html")  # case + trailing slash
    third = SourceRef(title="Richtlinie", url="https://x.test/r.pdf", type="pdf")
    p = _prog(sources=[_SRC, dup, third])
    consistency.check_program(p)
    assert [s.url for s in p.sources] == ["https://x.test/p", "https://x.test/r.pdf"]
    assert "doppelte Referenz" in p.notes


@pytest.mark.parametrize("status, ceiling", [
    ("gave-up:dead-link", "low"), ("needs_human", "low"), ("partial", "medium"), ("ok", "high"),
])
def test_confidence_never_outranks_its_status(status, ceiling):
    p = _prog(status=status, confidence="high")
    consistency.check_program(p)
    assert p.confidence == ceiling


def test_gaveup_keeps_its_status_and_is_not_promoted():
    p = _prog(status="gave-up:no-content", description="")
    consistency.check_program(p)
    assert p.status == "gave-up:no-content"   # a real give-up stays a give-up


def test_enforce_applies_to_every_program_and_preserves_existing_notes():
    emitted = EmitPrograms(programs=[
        _prog(notes="Seed war tot."),
        _prog(description="", notes="Seed war tot."),
    ])
    out = consistency.enforce(emitted)
    assert out.programs[0].status == "ok"
    assert out.programs[1].status == "needs_human"
    assert out.programs[0].notes == "Seed war tot."          # untouched program keeps its log
    assert out.programs[1].notes.startswith("Seed war tot.")  # corrected one appends to it
