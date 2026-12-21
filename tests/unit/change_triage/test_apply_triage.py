"""Repo-level tests for the change-triage agent's write path (apply_triage) and the
curator-conflict guard (unignore records a dismissed agent rule)."""

from __future__ import annotations

from src.freshness import suppress
from src.ingestion import repo
from tests.unit.freshness.test_worker import _FakeSB

# anchor→last differ only by a harmless ticker line between two stable anchors.
ANCHOR = "Cotation\n103.6\nEnde"
LAST = "Cotation\n99.9\nEnde"
HUNK = [" Cotation", "-103.6", "+99.9", " Ende"]
RULE_ID = suppress.rule_id(["Cotation"], ["Ende"])
# one ignore item as the runner builds it
IGN = [{"hunk": HUNK, "title": "Kurs-Ticker", "category": "widget", "note": "nur ein Börsenkurs"}]


def _sb(monkeypatch, rules=None, dismissed=None, anchor=ANCHOR, last=LAST):
    row = {"id": "s1", "program_id": "p1", "url": "http://x/a", "source_type": "html",
           "anchor_content": anchor, "last_content": last, "anchor_sig": "A",
           "history": [{"at": "t0", "sig": "A"}, {"at": "t1", "sig": "B"}],
           "ignore_rules": rules or [], "triage_dismissed": dismissed or []}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    return sb


def _updates(sb):
    return [p for (t, op, p) in sb.ops if t == "program_source_freshness" and op == "update"]


def _rule_update(sb):
    return next(p for p in _updates(sb) if "ignore_rules" in p)


def _sig_update(sb):
    return next(p for p in _updates(sb) if "triage_sig" in p)


def test_apply_adds_rule_with_agent_provenance_and_clears(monkeypatch):
    sb = _sb(monkeypatch)
    res = repo.apply_triage("p1", "http://x/a", IGN, [], {}, {}, "sig123")
    assert res["added"] == 1
    upd = _rule_update(sb)
    assert len(upd["ignore_rules"]) == 1
    rule = upd["ignore_rules"][0]
    assert rule["created_by"] == "agent"
    assert rule["title"] == "Kurs-Ticker" and rule["category"] == "widget" and rule["note"]
    assert upd["status"] is None                       # harmless-only → Aktuell
    assert _sig_update(sb)["triage_sig"] == "sig123"    # sig stamped


def test_apply_keeps_flag_when_real_change_remains(monkeypatch):
    sb = _sb(monkeypatch, anchor="Cotation\n103.6\nEnde\nFörderhöhe 50000",
             last="Cotation\n99.9\nEnde\nFörderhöhe 30000")
    repo.apply_triage("p1", "http://x/a", IGN, [], {"k": "Förderhöhe geändert"}, {}, "sig1")
    assert _rule_update(sb)["status"] == "changed"     # Förderhöhe change not swallowed
    assert _sig_update(sb)["triage_keep_notes"] == {"k": "Förderhöhe geändert"}


def test_apply_stamps_sig_even_with_no_rules(monkeypatch):
    # agent judged everything meaningful → no rules, but the sig + keep-notes MUST be stamped so
    # the unchanged diff isn't re-triaged and the „keep" note shows on the card.
    sb = _sb(monkeypatch)
    res = repo.apply_triage("p1", "http://x/a", [], [], {"k": "Frist geändert"}, {}, "sigX")
    assert res["added"] == 0
    assert not any("ignore_rules" in p for p in _updates(sb))   # no recompute write
    sig_upd = _sig_update(sb)
    assert sig_upd["triage_sig"] == "sigX" and sig_upd["triage_keep_notes"] == {"k": "Frist geändert"}


def test_apply_dedupes_existing_rule(monkeypatch):
    existing = {"id": RULE_ID, "before": ["Cotation"], "after": ["Ende"], "max_gap": 5, "sample": "x"}
    _sb(monkeypatch, rules=[existing])
    res = repo.apply_triage("p1", "http://x/a", IGN, [], {}, {}, "sig1")
    assert res["added"] == 0                            # same anchored region → not re-added


def test_apply_never_readds_a_dismissed_rule(monkeypatch):
    # curator previously deleted this agent rule → its id is remembered → agent must not re-add it.
    sb = _sb(monkeypatch, dismissed=[RULE_ID])
    res = repo.apply_triage("p1", "http://x/a", IGN, [], {}, {}, "sig1")
    assert res["added"] == 0
    assert _sig_update(sb)["triage_sig"] == "sig1"       # still marks the diff as judged


def _anchor_update(sb):
    return next(p for p in _updates(sb) if "anchor_content" in p)


def test_apply_unanchorable_ignore_splices_and_logs_as_adopt(monkeypatch):
    # a change at the very start has no before-context → no rule is possible. The confirmed-noise
    # change is spliced into the anchor so the source clears, and — since there is no rule to audit
    # it — recorded in adopted_log (by:agent) so it is not silent.
    sb = _sb(monkeypatch, anchor="OLD\nZ", last="NEW\nZ")
    hunk = ["-OLD", "+NEW", " Z"]
    res = repo.apply_triage(
        "p1", "http://x/a", [{"hunk": hunk, "title": None, "category": "sonstiges", "note": "n"}],
        [], {}, {}, "sigA")
    assert res == {"added": 0, "adopted": 1}
    upd = _anchor_update(sb)
    assert "NEW" in upd["anchor_content"] and "OLD" not in upd["anchor_content"]  # current spliced in
    assert upd["status"] is None                                                  # → Aktuell
    assert not upd["ignore_rules"]                                                 # no rule was possible
    assert upd["adopted_log"] and upd["adopted_log"][0]["by"] == "agent"          # audited


def test_apply_ignore_splices_current_into_anchor_to_clear(monkeypatch):
    # an anchorable ignore now BOTH adds a rule (future recurrence) AND splices the current value
    # into the anchor (self-heal) — so the hunk clears now even if the rule were one-sided. This is
    # the fix for the koenigswinter one-sided-residual case.
    sb = _sb(monkeypatch)  # ANCHOR/LAST differ only by the ticker line
    res = repo.apply_triage("p1", "http://x/a", IGN, [], {}, {}, "sigN")
    assert res == {"added": 1, "adopted": 0}                                          # rule, not adopt
    upd = _anchor_update(sb)
    assert "99.9" in upd["anchor_content"] and "103.6" not in upd["anchor_content"]  # current spliced in
    assert upd["status"] is None                                                      # cleared
    assert len(upd["ignore_rules"]) == 1                                              # rule kept for the future
    assert upd["adopted_log"] == []                                                   # an ignore is not an adopt


def test_apply_adopt_decision_logs_and_rebaselines(monkeypatch):
    # a one-time harmless change the agent decided to `adopt`: spliced into the anchor + recorded in
    # adopted_log (by:agent) WITH its title/category, source clears.
    sb = _sb(monkeypatch)
    res = repo.apply_triage(
        "p1", "http://x/a", [],
        [{"hunk": HUNK, "title": "Kurs-Aktualisierung", "category": "widget",
          "note": "einmalige Kursaktualisierung"}], {}, {}, "sigAd")
    assert res == {"added": 0, "adopted": 1}
    upd = _anchor_update(sb)
    assert "99.9" in upd["anchor_content"] and upd["status"] is None
    e = upd["adopted_log"][0]
    assert e["by"] == "agent" and e["note"] == "einmalige Kursaktualisierung" and e["region_key"]
    assert e["title"] == "Kurs-Aktualisierung" and e["category"] == "widget"  # label + badge for the UI
    assert e["body"] == HUNK and " Cotation" in e["body"]   # full hunk (with context) stored for the UI


def test_apply_stores_keep_titles(monkeypatch):
    # a title is recorded for EVERY verdict (not just rules) so a pending hunk gets a readable label.
    sb = _sb(monkeypatch)
    repo.apply_triage("p1", "http://x/a", [], [], {"k": "Frist geändert"},
                      {"k": "Neue Antragsfrist"}, "sigT")
    upd = _sig_update(sb)
    assert upd["triage_keep_titles"] == {"k": "Neue Antragsfrist"}
    assert upd["triage_keep_notes"] == {"k": "Frist geändert"}


def test_list_source_freshness_attaches_titles_by_hunk(monkeypatch):
    # the agent's title is re-attached to the matching diff hunk (by content), aligned to `diff`.
    from src.freshness import diff as diffmod
    anchor, last = "A\nB\nC", "A\nX\nC"
    d = diffmod.interpret("html", anchor, last)["diff"]
    key = diffmod.hunk_key(diffmod.split_hunks(d)[0])
    row = {"id": "s1", "program_id": "p1", "url": "http://x/a", "source_type": "html",
           "status": "changed", "anchor_content": anchor, "last_content": last,
           "history": [], "ignore_rules": [], "triage_keep_titles": {key: "Neue Antragsfrist"}}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    res = repo.list_source_freshness("p1")
    assert res[0]["hunk_titles"] == ["Neue Antragsfrist"]
    assert res[0]["hunk_notes"] == [None]          # no note recorded → falls back cleanly


def test_list_source_freshness_attaches_keep_notes_by_hunk(monkeypatch):
    # the agent's „keep" note is re-attached to the matching diff hunk (by content, not index).
    from src.freshness import diff as diffmod
    anchor, last = "A\nB\nC", "A\nX\nC"
    d = diffmod.interpret("html", anchor, last)["diff"]
    key = diffmod.hunk_key(diffmod.split_hunks(d)[0])
    row = {"id": "s1", "program_id": "p1", "url": "http://x/a", "source_type": "html",
           "status": "changed", "anchor_content": anchor, "last_content": last,
           "history": [], "ignore_rules": [], "triage_keep_notes": {key: "Betrag geändert"}}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    res = repo.list_source_freshness("p1")
    assert res[0]["hunk_notes"] == ["Betrag geändert"]


def test_unignore_agent_rule_records_dismissal(monkeypatch):
    rule = {"id": RULE_ID, "before": ["Cotation"], "after": ["Ende"], "max_gap": 5,
            "sample": "x", "created_by": "agent"}
    sb = _sb(monkeypatch, rules=[rule])
    repo.unignore_source("p1", "http://x/a", RULE_ID)
    dismissed_upd = next(p for p in _updates(sb) if "triage_dismissed" in p)
    assert RULE_ID in dismissed_upd["triage_dismissed"]


def test_unignore_curator_rule_does_not_record_dismissal(monkeypatch):
    rule = {"id": RULE_ID, "before": ["Cotation"], "after": ["Ende"], "max_gap": 5, "sample": "x"}
    sb = _sb(monkeypatch, rules=[rule])
    repo.unignore_source("p1", "http://x/a", RULE_ID)
    assert not any("triage_dismissed" in p for p in _updates(sb))   # human rules aren't guarded
