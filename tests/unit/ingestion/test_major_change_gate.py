"""The major-change gate's repo layer: the two review queues (acknowledge vs action-required) and
the approve/dismiss resolutions. The DB is stubbed so this exercises the orchestration, not SQL."""

from __future__ import annotations

import types

import src.freshness.worker as w
from src.ingestion import repo


class _FakeQ:
    def __init__(self, sb, table):
        self.sb, self.table, self.op, self.payload = sb, table, "select", None

    def select(self, *a, **k): return self
    def update(self, p): self.op, self.payload = "update", p; return self
    def eq(self, *a, **k): return self
    def in_(self, *a, **k): return self
    def is_(self, *a, **k): return self
    def limit(self, *a, **k): return self

    @property
    def not_(self): return self

    def execute(self):
        if self.op == "update":
            self.sb.updates.append((self.table, self.payload))
            return types.SimpleNamespace(data=[])
        return types.SimpleNamespace(data=self.sb.data.get(self.table, []))


class _FakeSB:
    def __init__(self, data=None):
        self.data, self.updates = data or {}, []

    def table(self, name): return _FakeQ(self, name)


def test_needs_approval_unions_major_sources_and_needs_human(monkeypatch):
    monkeypatch.setattr(repo, "_client", lambda: _FakeSB({
        "program_source_freshness": [{"program_id": "p1"}, {"program_id": "p2"}],   # major-change sources
        "funding_program_revisions": [{"program_id": "p2"}, {"program_id": "p3"}],  # needs_human deferrals
    }))
    assert set(repo._program_ids_needing_approval()) == {"p1", "p2", "p3"}   # union + dedup


def test_approve_clears_the_gate_and_enqueues_a_rescrape(monkeypatch):
    sb = _FakeSB()
    monkeypatch.setattr(repo, "_client", lambda: sb)
    monkeypatch.setattr(w, "_now", lambda: "t")
    enq = []
    monkeypatch.setattr(repo, "enqueue_rescrape", lambda pid: enq.append(pid))
    repo.approve_major_change("p1")
    assert enq == ["p1"]                                                     # → rescraper updates description
    assert any(t == "program_source_freshness" and p.get("major_change_at") is None for t, p in sb.updates)


def test_dismiss_reanchors_each_source_and_clears_the_gate(monkeypatch):
    sb = _FakeSB({"program_source_freshness": [{"url": "https://a"}, {"url": "https://b"}]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    monkeypatch.setattr(w, "_now", lambda: "t")
    resolved = []
    monkeypatch.setattr(repo, "resolve_source", lambda pid, url: resolved.append(url))
    res = repo.dismiss_major_change("p1")
    assert resolved == ["https://a", "https://b"]                            # accept new content as baseline
    assert res["dismissed"] == ["https://a", "https://b"]
    assert any(t == "program_source_freshness" and p.get("major_change_at") is None for t, p in sb.updates)
