"""No-network unit tests for the scraper agent + ingestion glue.

Covers the pure logic: the output schema, the graph's routing/budget/recovery
helpers, the worker's staging-row mapping, and the deterministic program-id helper
that mirrors the funding_programs trigger. No LLM or DB calls.
"""

from __future__ import annotations

import uuid

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import ValidationError

from src.assistants.scraper import graph as g
from src.assistants.scraper.schema import EmitPrograms, ScrapedProgram
from src.ingestion import repo as r
from src.ingestion import worker as w


def _program_dict(**over):
    base = {
        "name": "Test-Programm",
        "organization": "Test Stiftung",
        "description": "## Kurzbeschreibung\nEin Test.\n\n## Förderhöhe\nBis zu 100 %.",
        "sources": [{"title": "Programmseite", "url": "https://example.de/foerderung/", "type": "html"}],
        "status": "ok",
        "confidence": "high",
        "notes": "Seed abgerufen; Kernfakten vorhanden.",
    }
    base.update(over)
    return base


def _emit_tool_message(programs):
    return AIMessage(
        content="",
        tool_calls=[{
            "name": "EmitPrograms",
            "args": {"programs": programs},
            "id": "call_1",
            "type": "tool_call",
        }],
    )


# --- schema --------------------------------------------------------------------
def test_scraped_program_validates_minimal():
    p = ScrapedProgram(**_program_dict())
    assert p.group_id is None
    assert len(p.sources) == 1 and p.sources[0].type == "html"
    assert p.notes  # required


def test_emit_programs_wraps_list():
    emit = EmitPrograms(programs=[_program_dict(), _program_dict(name="Zweites")])
    assert len(emit.programs) == 2
    assert emit.programs[1].name == "Zweites"


def test_scraped_program_rejects_bad_status():
    with pytest.raises(ValidationError):
        ScrapedProgram(**_program_dict(status="totally-made-up"))


def test_scraped_program_requires_at_least_one_source():
    with pytest.raises(ValidationError):
        ScrapedProgram(**_program_dict(sources=[]))


def test_scraped_program_requires_notes():
    d = _program_dict()
    d.pop("notes")
    with pytest.raises(ValidationError):
        ScrapedProgram(**d)


# --- graph helpers -------------------------------------------------------------
def test_extract_emit_from_tool_call():
    msg = _emit_tool_message([_program_dict()])
    emit = g._extract_emit(msg)
    assert emit is not None and len(emit.programs) == 1


def test_extract_emit_from_plain_json_object():
    import json
    msg = AIMessage(content=json.dumps({"programs": [_program_dict()]}))
    emit = g._extract_emit(msg)
    assert emit is not None and emit.programs[0].name == "Test-Programm"


def test_extract_emit_from_bare_json_list():
    import json
    msg = AIMessage(content=json.dumps([_program_dict()]))
    emit = g._extract_emit(msg)
    assert emit is not None and len(emit.programs) == 1


def test_extract_emit_none_for_plain_text():
    assert g._extract_emit(AIMessage(content="just thinking out loud")) is None


def test_credits_used_weights_scrape_and_extract():
    msgs = [
        AIMessage(content="", tool_calls=[{"name": "scrape_page", "args": {"url": "u"}, "id": "1", "type": "tool_call"}]),
        AIMessage(content="", tool_calls=[{"name": "extract_page", "args": {"url": "u", "prompt": "p", "fields": ["x"]}, "id": "2", "type": "tool_call"}]),
        _emit_tool_message([_program_dict()]),  # EmitPrograms must NOT count
    ]
    assert g._credits_used(msgs) == 6  # scrape (1) + extract (5)


def test_credits_used_ignores_refused_fetch():
    # A fetch run_tools refused (over budget) carries the budget marker on its
    # ToolMessage — it was never executed/billed, so it must not draw down credits.
    msgs = [
        AIMessage(content="", tool_calls=[{"name": "extract_page", "args": {"url": "u", "prompt": "p", "fields": ["x"]}, "id": "2", "type": "tool_call"}]),
        ToolMessage(content=g._budget_too_low_msg(5, 2), tool_call_id="2"),
    ]
    assert g._credits_used(msgs) == 0


def test_format_provided_urls():
    out = g._format_provided_urls([{"role": "Programm", "url": "https://x.de"}])
    assert "Programm" in out and "https://x.de" in out


def test_should_continue_routes_emit_to_validate():
    state = {"messages": [_emit_tool_message([_program_dict()])]}
    assert g.should_continue(state) == "validate"


def test_should_continue_routes_fetch_to_continue():
    fetch = AIMessage(content="", tool_calls=[{"name": "scrape_page", "args": {"url": "u"}, "id": "1", "type": "tool_call"}])
    assert g.should_continue({"messages": [fetch]}) == "continue"


# --- URL validation (anti-hallucination) ---------------------------------------
from src.assistants.scraper import url_validation as uv  # noqa: E402


def _scrape_msg(url, call_id):
    return AIMessage(content="", tool_calls=[{"name": "scrape_page", "args": {"url": url}, "id": call_id, "type": "tool_call"}])


def test_norm_url_matches_trailing_slash_and_scheme():
    assert uv._norm_url("https://x.de/a/") == uv._norm_url("https://x.de/a")
    assert uv._norm_url("https://x.de/a#frag") == uv._norm_url("https://x.de/a")
    # a mutated path must NOT match (the classic hallucinated-locale-prefix case)
    assert uv._norm_url("https://foerderer.example.de/foerderungen") != uv._norm_url("https://foerderer.example.de/de/foerderungen/")


def test_fetched_ok_excludes_failed_empty_and_refused():
    msgs = [
        _scrape_msg("https://ok.de/a", "1"),
        ToolMessage(content="# real markdown content", tool_call_id="1"),
        _scrape_msg("https://bad.de/x", "2"),
        ToolMessage(content="SCRAPE_FAILED for https://bad.de/x: Timeout", tool_call_id="2"),
        _scrape_msg("https://empty.de/y", "3"),
        ToolMessage(content="SCRAPE_EMPTY for https://empty.de/y: no content", tool_call_id="3"),
        AIMessage(content="", tool_calls=[{"name": "extract_page", "args": {"url": "https://over.de/z", "prompt": "p", "fields": ["f"]}, "id": "4", "type": "tool_call"}]),
        ToolMessage(content=g._budget_too_low_msg(5, 2), tool_call_id="4"),
    ]
    assert uv.fetched_ok_urls(msgs) == {"https://ok.de/a"}


def test_verdict_maps_fingerprint_kinds():
    assert uv.verdict_from_fingerprint({"kind": "html"}) == "ok"
    assert uv.verdict_from_fingerprint({"kind": "pdf"}) == "ok"
    assert uv.verdict_from_fingerprint({"kind": "unreachable", "reason": "HTTP 404"}) == "dead"
    assert uv.verdict_from_fingerprint({"kind": "unreachable", "reason": "HTTP 410"}) == "dead"
    # transient / ambiguous → kept, not flagged
    assert uv.verdict_from_fingerprint({"kind": "unreachable", "reason": "Zeitüberschreitung"}) == "unknown"
    assert uv.verdict_from_fingerprint({"kind": "unreachable", "reason": "HTTP 500"}) == "unknown"
    assert uv.verdict_from_fingerprint({"kind": "unverifiable", "reason": "HTTP 403 – blockiert"}) == "unknown"


def test_dead_refs_flags_404_only():
    prog = ScrapedProgram(**_program_dict(sources=[
        {"title": "Programm", "url": "https://foerderer.example.de/de/foerderungen/", "type": "html"},
        {"title": "Richtlinie", "url": "https://foerderer.example.de/foerderungen", "type": "html"},
    ]))
    probe = lambda u: "dead" if "/de/" in u else "ok"
    dead = uv.dead_refs([prog], probe)
    assert dead == ["https://foerderer.example.de/de/foerderungen/"]  # the good one probes ok, not flagged


def test_dead_refs_probes_even_soft_fetched_urls():
    # the soft-404 case: SGAI 'fetched' the broken URL, but the httpx probe sees 404.
    prog = ScrapedProgram(**_program_dict(sources=[
        {"title": "P", "url": "https://x.de/soft404", "type": "html"}]))
    probed = []
    dead = uv.dead_refs([prog], lambda u: probed.append(u) or "dead")
    assert probed == ["https://x.de/soft404"] and dead == ["https://x.de/soft404"]


def test_dead_refs_skips_gaveup_programs():
    prog = ScrapedProgram(**_program_dict(status="gave-up:dead-link", sources=[
        {"title": "P", "url": "https://x.de/gone", "type": "html"}]))
    probed = []
    dead = uv.dead_refs([prog], lambda u: probed.append(u) or "dead")
    assert probed == [] and dead == []  # give-up not probed


def test_dead_refs_keeps_blocked_urls():
    prog = ScrapedProgram(**_program_dict(sources=[
        {"title": "P", "url": "https://blocked.de/x", "type": "html"}]))
    assert uv.dead_refs([prog], lambda u: "unknown") == []


def test_partition_fetched_removes_dead():
    fetched = {"https://x.de/good", "https://x.de/soft404/"}
    assert uv.partition_fetched(fetched, ["https://x.de/soft404"]) == {"https://x.de/good"}


def test_sanitize_drops_dead_and_repromotes_survivor():
    prog = ScrapedProgram(**_program_dict(sources=[
        {"title": "Programm", "url": "https://x.de/dead", "type": "html"},
        {"title": "Richtlinie", "url": "https://x.de/good", "type": "html"},
    ]))
    out = uv.sanitize(EmitPrograms(programs=[prog]), ["https://x.de/dead"], set())
    p = out.programs[0]
    assert [s.url for s in p.sources] == ["https://x.de/good"]  # survivor is now the main page
    assert "nicht erreichbar" in p.notes.lower()


def test_sanitize_falls_back_when_all_dead_and_downgrades():
    prog = ScrapedProgram(**_program_dict(status="ok", sources=[
        {"title": "Programm", "url": "https://x.de/dead", "type": "html"}]))
    out = uv.sanitize(EmitPrograms(programs=[prog]), ["https://x.de/dead"], {"https://x.de/real"})
    p = out.programs[0]
    assert [s.url for s in p.sources] == ["https://x.de/real"]
    assert p.status == "partial"


def test_sanitize_marks_gaveup_when_nothing_reachable():
    prog = ScrapedProgram(**_program_dict(status="ok", sources=[
        {"title": "Programm", "url": "https://x.de/dead", "type": "html"}]))
    out = uv.sanitize(EmitPrograms(programs=[prog]), ["https://x.de/dead"], set())
    p = out.programs[0]
    assert p.status == "gave-up:no-content"
    assert [s.url for s in p.sources] == ["https://x.de/dead"]  # kept so url column is non-null


def test_sanitize_noop_when_nothing_dead():
    prog = ScrapedProgram(**_program_dict())
    out = uv.sanitize(EmitPrograms(programs=[prog]), [], set())
    assert [s.url for s in out.programs[0].sources] == ["https://example.de/foerderung/"]


# --- worker mapping ------------------------------------------------------------
def test_program_to_row_maps_main_source_and_meta():
    program = ScrapedProgram(**_program_dict(group_id="grp1", notes="caveat"))
    job = w.ScrapeJobRow(id="job-1", dataset="default", provided_urls=[{"role": "Programm", "url": "https://example.de/foerderung/"}])
    row = w._program_to_row(program, job)

    assert row["url"] == program.sources[0].url    # sources[0] -> url column
    assert row["dataset"] == "default"             # from the job, not the program
    assert row["job_id"] == "job-1"
    assert row["review_status"] == "pending"
    assert row["scrape_status"] == "ok"
    assert row["group_id"] == "grp1"
    assert row["language"] == "de"
    # provenance fields land in source_meta, not top-level columns
    assert set(row["source_meta"]) == {"provided_urls", "sources", "notes"}
    assert row["source_meta"]["notes"] == "caveat"


def test_program_to_row_falls_back_to_seed_when_no_source():
    # defensive: schema forbids empty sources, but the not-null url column must survive
    # a malformed program dict all the same.
    job = w.ScrapeJobRow(id="j", dataset="default", provided_urls=[{"url": "https://seed.de/x"}])
    row = w._program_to_row({"name": "N", "organization": "O", "sources": []}, job)
    assert row["url"] == "https://seed.de/x"


# --- promotion id helper -------------------------------------------------------
def test_expected_program_id_matches_postgres_uuidv5():
    url, name = "https://example.de/foerderung/", "Test-Programm"
    expected = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{url}|{name}"))
    assert r._expected_program_id(url, name) == expected
