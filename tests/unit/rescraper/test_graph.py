"""Pure-logic tests for the rescraper graph: input formatting, tier resolution, terminal-answer
extraction, and routing. No network."""

from __future__ import annotations

from types import SimpleNamespace

from src.assistants.rescraper import graph as g
from src.assistants.rescraper.schema import EmitRescrape

_SOURCES = [{
    "url": "https://x/a", "source_type": "html",
    "diff": [" ctx", "-Für Anträge ab 21.07.2026", " ende"],
    "keep_titles": ["Neue Antragsfrist"], "keep_notes": ["Frist der Beschreibung betroffen"],
    "last_content": "voller neuer Seitentext",
}]


def test_fmt_changes_wraps_source_and_annotations():
    out = g._fmt_changes(_SOURCES)
    assert '<QUELLE url="https://x/a">' in out and "</QUELLE>" in out
    assert "-Für Anträge ab 21.07.2026" in out
    assert "Triage-Einschätzung" in out and "Neue Antragsfrist" in out


def test_fmt_source_text_caps_and_wraps():
    long = [{"url": "u", "last_content": "A" * 10_000}]
    out = g._fmt_source_text(long)
    assert out.count("A") <= g._SOURCE_TEXT_CAP and '<QUELLE url="u">' in out


def test_fmt_sources_lists_urls_with_status():
    out = g._fmt_sources([{"url": "https://x/a", "source_type": "html", "reachable": True},
                          {"url": "https://x/b.pdf", "source_type": "pdf", "reachable": False,
                           "unreachable_since": "2026-05-01T00:00:00+00:00"}])
    assert "- https://x/a (html, erreichbar)" in out
    assert "- https://x/b.pdf (pdf, offline seit 2026-05-01)" in out


def test_tier_settings_default_is_standard():
    budget, model, guidance = g._tier_settings({"tier": None}, {"configurable": {}})
    assert guidance == "standard" and budget == 20   # fetch-everything + repair-climb budget


def test_extract_rescrape_from_tool_call():
    msg = SimpleNamespace(
        tool_calls=[{"name": "EmitRescrape",
                     "args": {"outcome": "no_change_needed", "description": None, "notes": "Beiwerk"}}],
        content="",
    )
    got = g._extract_rescrape(msg)
    assert isinstance(got, EmitRescrape) and got.outcome == "no_change_needed"


def test_extract_rescrape_from_plain_json():
    msg = SimpleNamespace(
        tool_calls=[],
        content='{"outcome": "needs_human", "description": null, "notes": "mehrdeutig"}',
    )
    got = g._extract_rescrape(msg)
    assert isinstance(got, EmitRescrape) and got.outcome == "needs_human"


def test_extract_rescrape_none_when_unparseable():
    assert g._extract_rescrape(SimpleNamespace(tool_calls=[], content="nur Text")) is None


def test_should_continue_routes_to_validate_on_emit():
    msg = SimpleNamespace(
        tool_calls=[{"name": "EmitRescrape", "args": {"outcome": "needs_human", "notes": "x"}}],
        content="",
    )
    assert g.should_continue({"messages": [msg]}) == "validate"
    assert g.should_continue({"messages": [SimpleNamespace(tool_calls=[], content="")]}) == "continue"
