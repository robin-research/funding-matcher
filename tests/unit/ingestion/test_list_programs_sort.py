"""list_programs: curator-selectable sort (name / checked / updated / created), default name A–Z,
with a stable name tiebreak on date sorts."""

from __future__ import annotations

import pytest

from src.ingestion import repo
from tests.unit.freshness.test_worker import _FakeSB


def _sb(monkeypatch):
    sb = _FakeSB(store={"funding_programs": [{"id": "p1", "name": "A"}]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    return sb


def test_default_sort_is_name_ascending(monkeypatch):
    sb = _sb(monkeypatch)
    repo.list_programs()
    assert sb.orders == [("name", False)]


@pytest.mark.parametrize("sort, col", [
    ("checked", "source_checked_at"),
    ("updated", "updated_at"),
    ("created", "created_at"),
])
def test_date_sorts_are_desc_with_name_tiebreak(monkeypatch, sort, col):
    sb = _sb(monkeypatch)
    repo.list_programs(sort=sort)
    assert sb.orders == [(col, True), ("name", False)]   # newest first, stable secondary key


def test_unknown_sort_falls_back_to_name(monkeypatch):
    sb = _sb(monkeypatch)
    repo.list_programs(sort="bogus")
    assert sb.orders == [("name", False)]
