"""EmitRescrape validators — the self-correcting behaviour that keeps one stray field from
producing a broken update (a lesson carried over from the change-triage agent)."""

from __future__ import annotations

from src.assistants.rescraper.schema import EmitRescrape


def test_updated_keeps_description():
    e = EmitRescrape(outcome="updated", description="## Kurzbeschreibung\nX", notes="Frist ergänzt")
    assert e.outcome == "updated" and e.description.startswith("## Kurzbeschreibung")


def test_updated_without_description_downgrades_to_needs_human():
    # an "updated" with no text is unusable → downgrade, don't emit a broken update
    e = EmitRescrape(outcome="updated", description="   ", notes="n")
    assert e.outcome == "needs_human" and e.description is None
    assert "needs_human" in e.notes.lower() or "updated" in e.notes


def test_no_change_drops_stray_description():
    e = EmitRescrape(outcome="no_change_needed", description="junk that must not be applied", notes="Beiwerk")
    assert e.outcome == "no_change_needed" and e.description is None


def test_needs_human_drops_stray_description():
    e = EmitRescrape(outcome="needs_human", description="draft", notes="mehrdeutig")
    assert e.outcome == "needs_human" and e.description is None


def test_empty_string_description_coerced_to_none():
    e = EmitRescrape(outcome="no_change_needed", description="", notes="n")
    assert e.description is None


def test_unknown_outcome_coerced_to_needs_human():
    # single-object output: a stray outcome should degrade to the safe default, not raise
    e = EmitRescrape(outcome="maybe", description=None, title="X", notes="n")
    assert e.outcome == "needs_human"


def test_title_synthesized_when_missing():
    assert EmitRescrape(outcome="updated", description="X", notes="n").title == "Beschreibung aktualisiert"
    assert EmitRescrape(outcome="no_change_needed", title="  ", notes="n").title == "Keine Beschreibungsänderung"
    # a real title is preserved
    assert EmitRescrape(outcome="updated", description="X", title="Neue Frist", notes="n").title == "Neue Frist"
    # the updated→needs_human downgrade resets the title to match
    e = EmitRescrape(outcome="updated", description=None, title="Wird ignoriert", notes="n")
    assert e.outcome == "needs_human" and e.title == "Manuelle Prüfung nötig"
