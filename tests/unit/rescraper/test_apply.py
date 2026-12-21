"""apply_rescrape branching + optimistic-concurrency guard. The DB collaborators (update_program,
resolve_source, _record_revision, gather_rescrape_context) are stubbed so this exercises the real
decision logic without a database."""

from __future__ import annotations

import pytest

from src.ingestion import repo


def _ctx(base_sig="B0"):
    return {
        "program": {"id": "p1", "name": "P", "description": "old", "source_meta": {"sources": [{"url": "u1"}]}},
        "sources": [
            {"url": "u1", "diff_sig": "d1", "prev_anchor_sig": "a1", "prev_anchor_content": "old1"},
            {"url": "u2", "diff_sig": "d2", "prev_anchor_sig": "a2", "prev_anchor_content": "old2"},
        ],
        "all_sources": [{"url": "u1", "reachable": True}, {"url": "u2", "reachable": True}],
        "base_sig": base_sig,
    }


def _patch(monkeypatch, ctx):
    calls = {"update_program": [], "resolve_source": [], "revision": [], "rescrape_log": [], "deltas": []}
    monkeypatch.setattr(repo, "gather_rescrape_context", lambda pid: ctx)
    monkeypatch.setattr(repo, "update_program",
                        lambda pid, fields, **k: calls["update_program"].append((pid, fields)) or {"id": pid})
    monkeypatch.setattr(repo, "resolve_source",
                        lambda pid, url: calls["resolve_source"].append((pid, url)) or {"ok": True})
    monkeypatch.setattr(repo, "_record_revision",
                        lambda *a, **k: calls["revision"].append((a, k)) or {"id": "r1"})
    monkeypatch.setattr(repo, "_append_rescrape_log",
                        lambda *a, **k: calls["rescrape_log"].append(a))
    monkeypatch.setattr(repo, "get_program", lambda pid: ctx["program"])
    monkeypatch.setattr(repo, "_stamp_rescrape_checked", lambda pid, now: None)
    monkeypatch.setattr(repo, "_apply_source_deltas",
                        lambda *a, **k: calls["deltas"].append((a, k)) or ({"added": ["n"], "removed": [], "replaced": []}, []))
    return calls


def test_updated_writes_description_snapshots_revision_and_logs(monkeypatch):
    calls = _patch(monkeypatch, _ctx())
    res = repo.apply_rescrape("p1", "updated", "## Kurzbeschreibung\nX", "Frist ergänzt",
                              title="Neue Frist ergänzt", base_sig="B0")
    assert res["outcome"] == "updated"
    assert calls["update_program"][0][1]["description"].startswith("## Kurzbeschreibung")
    assert not calls["resolve_source"]                      # updated re-anchors via update_program
    (prog_id, desc, origin, outcome, notes, refs, by), kw = calls["revision"][0]
    assert origin == "rescraper" and outcome == "updated" and desc.startswith("## Kurz")
    assert kw["title"] == "Neue Frist ergänzt"              # title reaches the revision
    assert refs["sources"][0]["prev_anchor_content"] == "old1"  # revert snapshot captured
    # rescrape_log written for the consumed sources, carrying outcome + title
    rl = calls["rescrape_log"][0]
    assert rl[2] == "updated" and rl[3] == "Neue Frist ergänzt"


def test_no_change_reanchors_each_source_writes_null_revision_and_logs(monkeypatch):
    calls = _patch(monkeypatch, _ctx())
    repo.apply_rescrape("p1", "no_change_needed", None, "reines Beiwerk",
                        title="Widget aktualisiert", base_sig="B0")
    assert [u for _, u in calls["resolve_source"]] == ["u1", "u2"]
    assert not calls["update_program"]
    (_, desc, _, outcome, _, _, _), kw = calls["revision"][0]
    assert desc is None and outcome == "no_change_needed" and kw["title"] == "Widget aktualisiert"
    assert calls["rescrape_log"] and calls["rescrape_log"][0][2] == "no_change_needed"


def test_needs_human_touches_nothing_and_does_not_log(monkeypatch):
    calls = _patch(monkeypatch, _ctx())
    repo.apply_rescrape("p1", "needs_human", None, "Programmstatus unklar",
                        title="Manuelle Prüfung nötig", base_sig="B0")
    assert not calls["update_program"] and not calls["resolve_source"]
    (_, desc, _, outcome, _, refs, _), _ = calls["revision"][0]
    assert desc is None and outcome == "needs_human" and refs is None
    assert not calls["rescrape_log"]                        # a still-flagged source needs no log entry


def test_stale_base_sig_raises_conflict(monkeypatch):
    _patch(monkeypatch, _ctx(base_sig="B0"))
    with pytest.raises(repo.RescrapeConflict):
        repo.apply_rescrape("p1", "updated", "X", "n", base_sig="STALE")


def test_updated_that_applies_nothing_downgrades_to_needs_human(monkeypatch):
    calls = _patch(monkeypatch, _ctx())
    # updated but no description and no source deltas → nothing to apply → defer
    res = repo.apply_rescrape("p1", "updated", None, "n", base_sig="B0")
    assert res["outcome"] == "needs_human"
    assert not calls["update_program"] and not calls["deltas"]
    _, _, _, outcome, _, _, _ = calls["revision"][0][0]
    assert outcome == "needs_human"


def test_updated_with_source_delta_and_no_text_applies_deltas(monkeypatch):
    calls = _patch(monkeypatch, _ctx())
    res = repo.apply_rescrape("p1", "updated", None, "n", title="PDF ergänzt",
                              add_sources=[{"title": "R", "url": "https://x/r.pdf", "type": "pdf"}], base_sig="B0")
    assert res["outcome"] == "updated" and calls["deltas"]        # deltas applied
    assert not calls["update_program"]                            # no description write
    (_, desc, _, outcome, _, _, _), kw = calls["revision"][0]
    assert desc is None and outcome == "updated" and kw.get("source_changes")


def test_description_diff_segments_marks_changed_value_line():
    old = "## Kurzbeschreibung\nAlt\n## Frist\n31.12.2023"
    new = "## Kurzbeschreibung\nAlt\n## Frist\n20.07.2026"
    segs = repo._description_diff_segments(old, new)
    ops = [s["op"] for s in segs]
    assert "equal" in ops and "delete" in ops and "insert" in ops
    assert "31.12.2023" in next(s for s in segs if s["op"] == "delete")["text"]
    assert "20.07.2026" in next(s for s in segs if s["op"] == "insert")["text"]


def test_description_diff_no_previous_is_all_insert():
    segs = repo._description_diff_segments("", "## Neu\nInhalt")
    assert segs and all(s["op"] == "insert" for s in segs) and "## Neu" in segs[0]["text"]


def test_update_program_records_a_curator_revision_on_description_change(monkeypatch):
    """A manual description edit must appear in „Beschreibungs-Verlauf" (and be revertible) — exactly
    one revision, and only when the text actually changed. Internal callers opt out (they log their
    own richer revision), so there is never a double entry."""
    existing = {"id": "p1", "description": "old", "is_obsolete": False}
    monkeypatch.setattr(repo, "get_program", lambda pid: existing)

    class _T:
        def update(self, *a, **k): return self
        def eq(self, *a, **k): return self
        def execute(self): return type("R", (), {"data": [{"id": "p1"}]})()

    monkeypatch.setattr(repo, "_client", lambda: type("SB", (), {"table": lambda self, *a, **k: _T()})())
    recs: list = []
    monkeypatch.setattr(repo, "_record_revision", lambda *a, **k: recs.append(a) or {"id": "r"})

    repo.update_program("p1", {"description": "new"})            # changed → one curator revision
    assert len(recs) == 1 and recs[0][2] == "curator" and recs[0][1] == "new"

    recs.clear(); repo.update_program("p1", {"description": "old"})  # unchanged → none
    assert recs == []

    recs.clear(); repo.update_program("p1", {"description": "x"}, _record_revision_origin=None)  # opt-out
    assert recs == []

    recs.clear(); repo.update_program("p1", {"name": "X"})       # non-description edit → none
    assert recs == []


def test_rejected_source_removal_becomes_a_clear_review_flag(monkeypatch):
    # the agent proposes removing the program's last reachable source; the floor blocks it, so nothing
    # is applied — the record must be an explicit review flag, not a misleading „…entfernt" no-op.
    calls = _patch(monkeypatch, _ctx())
    monkeypatch.setattr(repo, "_apply_source_deltas", lambda *a, **k: (
        None, [{"url": "https://x/p.pdf", "reason": "letzte erreichbare Quelle — kann nicht entfernt werden"}]))
    res = repo.apply_rescrape("p1", "updated", None, "Merkblatt offline; entfernen.",
                              title="Veraltetes Merkblatt entfernt",
                              remove_sources=["https://x/p.pdf"], base_sig="B0")
    assert res["outcome"] == "needs_human" and not calls["update_program"]
    (_, desc, _, outcome, note, _, _), kw = calls["revision"][0]
    assert desc is None and outcome == "needs_human"
    assert kw["title"] == "Referenz-Vorschlag — Prüfung nötig"       # not the misleading agent title
    assert "nicht angewendet" in note and "letzte erreichbare" in note  # explains WHY nothing happened


def test_source_changes_diff():
    old = [{"url": "https://a", "title": "A", "type": "pdf"}, {"url": "https://b"}]
    new = [{"url": "https://b"}, {"url": "https://c", "title": "C"}]
    d = repo._source_changes_diff(old, new)
    assert d["added"] == ["https://c"] and d["removed"] == ["https://a"]
    # refs names every touched URL so the Änderungsverlauf can label a removed ref, not just its URL.
    assert d["refs"]["https://a"] == {"title": "A", "type": "pdf"}
    assert d["refs"]["https://c"]["title"] == "C"
    assert repo._source_changes_diff(old, old) is None          # unchanged → None


def test_invert_source_item_undoes_each_delta():
    cur = [{"url": "https://a", "title": "A", "type": "html"}, {"url": "https://b", "title": "B", "type": "html"}]
    # undo an ADD → the added ref is dropped from the current list.
    sc_add = {"added": ["https://b"], "removed": [], "replaced": [], "refs": {}}
    new, label = repo._invert_source_item(cur, sc_add, "https://b")
    assert [s["url"] for s in new] == ["https://a"] and "rückgängig" in label
    # undo a REMOVE → the removed ref comes back, named from refs (title/type reconstructed).
    sc_rm = {"added": [], "removed": ["https://c"], "replaced": [], "refs": {"https://c": {"title": "C", "type": "pdf"}}}
    new, label = repo._invert_source_item(cur, sc_rm, "https://c")
    assert {"url": "https://c", "title": "C", "type": "pdf"} in new and "wiederhergestellt" in label
    # undo a REPLACE (clicked on either side) → new URL dropped, old URL restored.
    sc_rep = {"added": [], "removed": [], "replaced": [{"old_url": "https://old", "new_url": "https://a"}],
              "refs": {"https://old": {"title": "Alt", "type": "html"}}}
    new, label = repo._invert_source_item(cur, sc_rep, "https://a")
    urls = [s["url"] for s in new]
    assert "https://a" not in urls and "https://old" in urls and "Ersetzung" in label


def test_invert_source_item_rejects_unrelated_url():
    with pytest.raises(repo.IngestError):
        repo._invert_source_item([{"url": "https://a"}], {"added": [], "removed": [], "replaced": []}, "https://z")


def test_invert_source_item_touches_only_the_selected_url():
    # a program with three refs; the revision added `b`. Undoing JUST `b` must leave a and c exactly
    # as they are — reverting one reference never disturbs the others.
    cur = [{"url": "https://a", "title": "A"}, {"url": "https://b", "title": "B"}, {"url": "https://c", "title": "C"}]
    sc = {"added": ["https://b"], "removed": [], "replaced": [], "refs": {}}
    new, _ = repo._invert_source_item(cur, sc, "https://b")
    assert [s["url"] for s in new] == ["https://a", "https://c"]
    assert {"url": "https://a", "title": "A"} in new and {"url": "https://c", "title": "C"} in new


def _patch_revert(monkeypatch, rev, program):
    """Stub the DB collaborators of revert_revision_item so its branching logic can be exercised."""
    calls = {"restore": [], "update": [], "revision": [], "prior": []}

    class _Q:
        def select(self, *a, **k): return self
        def eq(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def execute(self): return type("R", (), {"data": [rev]})()

    monkeypatch.setattr(repo, "_client", lambda: type("SB", (), {"table": lambda self, *a, **k: _Q()})())
    monkeypatch.setattr(repo, "get_program", lambda pid: program)
    monkeypatch.setattr(repo, "_restore_sources_snapshot", lambda pid, snap, now: calls["restore"].append(snap))
    monkeypatch.setattr(repo, "update_program", lambda pid, fields, **k: calls["update"].append(fields))
    monkeypatch.setattr(repo, "_record_revision", lambda *a, **k: calls["revision"].append((a, k)) or {"id": "rv"})
    monkeypatch.setattr(repo, "_prior_description", lambda pid, before: calls["prior"].append(before) or "ALTE BESCHREIBUNG")
    import src.freshness.worker as w
    monkeypatch.setattr(w, "_now", lambda: "t9")
    return calls


def test_revert_revision_item_description_rolls_back_to_prior(monkeypatch):
    rev = {"id": "r1", "created_at": "t5", "description": "NEUE BESCHREIBUNG", "source_changes": None}
    calls = _patch_revert(monkeypatch, rev, {"source_meta": {"sources": []}})
    res = repo.revert_revision_item("p1", "r1", "description")
    assert res["kind"] == "description"
    assert calls["update"][0]["description"] == "ALTE BESCHREIBUNG"     # restored the prior text
    (_, desc, origin, *_), _ = calls["revision"][0]
    assert origin == "revert" and desc == "ALTE BESCHREIBUNG"


def test_revert_revision_item_source_undoes_single_ref(monkeypatch):
    # revision added https://b; undoing it restores the list to just https://a.
    rev = {"id": "r1", "created_at": "t5", "description": None,
           "source_changes": {"added": ["https://b"], "removed": [], "replaced": [], "refs": {}}}
    program = {"source_meta": {"sources": [{"url": "https://a"}, {"url": "https://b"}]}}
    calls = _patch_revert(monkeypatch, rev, program)
    res = repo.revert_revision_item("p1", "r1", "source", "https://b")
    assert res["kind"] == "source"
    assert [s["url"] for s in calls["restore"][0]] == ["https://a"]     # b dropped, a kept
    assert not calls["update"]                                         # no description touched


def test_base_sig_is_stable_regardless_of_source_order():
    a = repo._rescrape_base_sig([{"url": "u1", "diff_sig": "d1"}, {"url": "u2", "diff_sig": "d2"}])
    b = repo._rescrape_base_sig([{"url": "u2", "diff_sig": "d2"}, {"url": "u1", "diff_sig": "d1"}])
    assert a == b
