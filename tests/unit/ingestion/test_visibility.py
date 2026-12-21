"""Program visibility: hidden programs stay in the DB, the admin panel and the monitoring chain,
but are excluded from every search path.

Auto-hiding is ONE-WAY — a record the scraper could not attribute safely (`needs_human`) or gave
up on is hidden on promote, but promoting a now-`ok` scrape never un-hides a program a curator
hid deliberately. Un-hiding is always a person's decision.
"""

from __future__ import annotations

import json

import pytest

from db_seed import generate_seed
from src.ingestion import repo
from tests.unit.freshness.test_worker import _FakeSB


def _staging(status: str) -> dict:
    return {
        "id": "s1", "review_status": "pending", "name": "Programm A", "organization": "Stiftung X",
        "url": "https://x.test/p", "description": "## Kurzbeschreibung\nText", "dataset": "primary",
        "source_meta": {"status": status, "sources": [{"url": "https://x.test/p"}]},
    }


def _promote(monkeypatch, status: str, target=None):
    sb = _FakeSB(store={"scraped_programs": [_staging(status)],
                        "funding_programs": [{"id": "p1", "description": "alt"}],
                        "funding_program_revisions": []})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    monkeypatch.setattr(repo, "_record_revision", lambda *a, **k: {})
    repo.promote("s1", promotion_target=target, reviewer="curator@test")
    return sb


def _written(sb, op):
    return [p for (t, o, p) in sb.ops if t == "funding_programs" and o == op]


@pytest.mark.parametrize("status, expected", [
    ("ok", False), ("partial", False),
    ("needs_human", True), ("gave-up:dead-link", True), ("gave-up:no-content", True),
])
def test_promote_hides_only_unservable_records(monkeypatch, status, expected):
    sb = _promote(monkeypatch, status)
    assert _written(sb, "insert")[0]["hidden"] is expected


def test_promote_into_existing_never_unhides(monkeypatch):
    """A curator may have hidden a program deliberately; a later successful scrape must not
    silently put it back into search."""
    sb = _promote(monkeypatch, "ok", target="p1")
    assert "hidden" not in _written(sb, "update")[0]      # flag left untouched


def test_promote_into_existing_can_still_hide(monkeypatch):
    sb = _promote(monkeypatch, "needs_human", target="p1")
    assert _written(sb, "update")[0]["hidden"] is True


def test_hidden_is_curator_editable():
    assert "hidden" in repo._EDITABLE_PROGRAM_FIELDS
    assert "hidden" in repo._PROGRAM_LIST_FIELDS      # so the admin list can badge it


def test_patch_model_covers_every_editable_field():
    """The PATCH body is a typed model: a field the repo accepts but the model omits is silently
    dropped by Pydantic, so the request 200s and writes nothing. Keep the two in lockstep."""
    from src.api.routers.ingest import ProgramUpdate

    missing = repo._EDITABLE_PROGRAM_FIELDS - set(ProgramUpdate.model_fields)
    assert not missing, f"editable in repo but not accepted by PATCH: {sorted(missing)}"


def test_seed_keeps_needs_human_but_hides_it(tmp_path):
    """gave-ups produced nothing and are dropped; needs_human found content that just could not
    be attributed — it is seeded, hidden, and stays monitored."""
    src = tmp_path / "scraped.jsonl"
    rows = [
        {"name": "A", "organization": "O", "description": "d", "status": "ok",
         "sources": [{"title": "t", "url": "https://a.test/", "type": "html"}], "notes": ""},
        {"name": "B", "organization": "O", "description": "d", "status": "needs_human",
         "sources": [{"title": "t", "url": "https://b.test/", "type": "html"}], "notes": ""},
        {"name": "C", "organization": "O", "description": "d", "status": "gave-up:dead-link",
         "sources": [{"title": "t", "url": "https://c.test/", "type": "html"}], "notes": ""},
    ]
    src.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    loaded = generate_seed.load_rows_from_scraped(src)

    by_name = {r["name"]: r for r in loaded}
    assert set(by_name) == {"A", "B"}          # the gave-up is dropped entirely
    assert by_name["A"]["hidden"] is False
    assert by_name["B"]["hidden"] is True
