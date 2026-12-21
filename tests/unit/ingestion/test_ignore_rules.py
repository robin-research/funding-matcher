"""Repo-level tests for curator „harmless" marks and resolve.

New semantics (docs/curator-change-review.md):
* mark harmless  → add a rule, KEEP the anchor, recompute (harmless-only clears; a
  co-occurring real change stays flagged).
* delete a rule  → remove it, KEEP the anchor, recompute (region diffs again).
* resolve        → re-anchor to current (reset history), KEEP the rules.
"""

from __future__ import annotations

import pytest

from src.ingestion import repo
from tests.unit.freshness.test_worker import _FakeSB

# anchor → last differ only by the (harmless) ticker line between two stable anchors.
ANCHOR = "Cotation\n103.6 € +0.90%\nNeues Fenster"
LAST = "Cotation\n99.9 € -0.2%\nNeues Fenster"
HUNK = [" Cotation", "-103.6 € +0.90%", "+99.9 € -0.2%", " Neues Fenster"]


def _sb(monkeypatch, rules=None, anchor=ANCHOR, last=LAST):
    row = {"id": "s1", "program_id": "p1", "url": "http://x/a", "source_type": "html",
           "anchor_content": anchor, "last_content": last, "anchor_sig": "A",
           "history": [{"at": "t0", "sig": "A"}, {"at": "t1", "sig": "B"}],
           "ignore_rules": rules or []}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    return sb, row


def _src_update(sb):
    return [p for (t, op, p) in sb.ops if t == "program_source_freshness" and op == "update"][-1]


def test_mark_adds_rule_keeps_anchor_and_clears(monkeypatch):
    sb, _ = _sb(monkeypatch)
    res = repo.mark_source_harmless("p1", "http://x/a", HUNK)
    assert res["ok"] and res["rule"]["before"] == ["Cotation"] and res["rule"]["after"] == ["Neues Fenster"]
    upd = _src_update(sb)
    assert len(upd["ignore_rules"]) == 1               # rule stored
    assert "anchor_content" not in upd                 # anchor NOT re-baselined
    assert upd["status"] is None                       # harmless-only change → Aktuell
    assert upd["last_sig"] == upd["anchor_sig"]        # suppressed(anchor) == suppressed(last)
    assert upd["history"][0]["sig"] == upd["anchor_sig"]  # anchor box re-stamped → stays 'A' (no ABBB→BCCC)
    assert upd["history"][1]["sig"] == "B"             # the change keeps its letter (green in the UI)
    assert len(upd["history"]) == 2                    # history preserved


def test_mark_keeps_flag_when_real_change_remains(monkeypatch):
    # anchor→last has TWO diffs; the marked hunk only covers the ticker → still Veraltet,
    # and the real Förderhöhe change is NOT swallowed into the anchor.
    anchor = "Cotation\n103.6 €\nNeues Fenster\nFörderhöhe 50.000 €"
    last = "Cotation\n99.9 €\nNeues Fenster\nFörderhöhe 30.000 €"
    sb, _ = _sb(monkeypatch, anchor=anchor, last=last)
    repo.mark_source_harmless("p1", "http://x/a", [" Cotation", "-103.6 €", "+99.9 €", " Neues Fenster"])
    upd = _src_update(sb)
    assert upd["status"] == "changed"                  # the Förderhöhe change remains
    assert "anchor_content" not in upd                 # real change NOT accepted


def test_mark_rejects_unanchorable_hunk(monkeypatch):
    _sb(monkeypatch)
    with pytest.raises(ValueError):
        repo.mark_source_harmless("p1", "http://x/a", ["-only removed", "+only added"])  # no context


def test_unignore_removes_rule_keeps_anchor(monkeypatch):
    rule = {"id": "r1", "before": ["Cotation"], "after": ["Neues Fenster"], "max_gap": 5, "sample": "x"}
    sb, _ = _sb(monkeypatch, rules=[rule])
    repo.unignore_source("p1", "http://x/a", "r1")
    upd = _src_update(sb)
    assert upd["ignore_rules"] == []
    assert "anchor_content" not in upd                 # no re-baseline
    assert upd["status"] == "changed"                  # region diffs again (ticker differs)


def test_recompute_program_aggregate_reflects_sources(monkeypatch):
    # Guards the Issue-3 invariant: a program's is_obsolete must follow its sources.
    # (The old mark-harmless set a source ok but never re-aggregated, leaving is_obsolete
    #  stuck True — and obsolete programs are excluded from the sweep, so it never healed.)
    from src.freshness import worker as w
    NOW = "2026-07-08T00:00:00+00:00"

    sb = _FakeSB(store={"program_source_freshness": [{"url": "u1", "status": None}, {"url": "u2", "status": None}]})
    w.recompute_program(sb, "p1", NOW)
    up = [p for (t, op, p) in sb.ops if t == "funding_programs" and op == "update"][-1]
    assert up["is_obsolete"] is False and up["source_check_status"] is None   # all Aktuell → not obsolete

    sb2 = _FakeSB(store={"program_source_freshness": [{"url": "u1", "status": None}, {"url": "u2", "status": "changed"}]})
    w.recompute_program(sb2, "p1", NOW)
    up2 = [p for (t, op, p) in sb2.ops if t == "funding_programs" and op == "update"][-1]
    assert up2["is_obsolete"] is True and up2["source_check_status"] == "changed"  # one changed → obsolete


def test_resolve_reanchors_and_keeps_rules(monkeypatch):
    rule = {"id": "r1", "before": ["Cotation"], "after": ["Neues Fenster"], "max_gap": 5, "sample": "x"}
    sb, _ = _sb(monkeypatch, rules=[rule])
    repo.resolve_source("p1", "http://x/a")
    upd = _src_update(sb)
    assert upd["anchor_content"] == LAST               # re-anchored to current content
    assert len(upd["history"]) == 1                    # history reset
    assert len(upd["ignore_rules"]) == 1               # rules KEPT
    assert upd["status"] is None                       # cleared
