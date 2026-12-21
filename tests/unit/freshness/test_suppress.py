"""Unit tests for curator-„harmless" suppression (src/freshness/suppress.py)."""

from __future__ import annotations

from src.freshness import suppress as s

# The BNP ticker hunk (from a real diff), as unified-diff body lines.
TICKER_HUNK = [
    " Cotation",
    "-103.6 € +0.90%",
    "-2026-07-06 17:36:13 (PARIS TIME)",
    "+103.36 € -0.23%",
    "+2026-07-07 09:27:37 (PARIS TIME)",
    " Neues Fenster",
]


def test_rule_gap_spans_interspersed_context():
    # weather-widget shape: the changed region has CONTEXT lines interspersed. max_gap must
    # cover the whole slot (changes + interior context), else the after-anchor is out of range
    # and the rule matches nothing (the bug that left such sources „Geändert" after marking).
    hunk = [
        " Presse",
        "+Korbach", "+21", "+Marburg",
        " Michelstadt",                 # interior context
        "+28", "-Marburg", "+Kassel",
        " Darmstadt",                   # interior context
        "-Kassel", "+27",
        " Wetterdienst",
    ]
    r = s.rule_from_hunk(hunk)
    assert r["before"] == ["Presse"] and r["after"] == ["Wetterdienst"]
    current = ["Presse", "Korbach", "21", "Marburg", "Michelstadt", "28", "Kassel",
               "Darmstadt", "27", "Wetterdienst"]
    assert s.rule_matches(current, r) is True          # gap covers the full block now
    assert s.rule_slice(current, r) == current[1:9]     # everything between the anchors


def test_rule_slice_returns_ignored_lines():
    r = s.rule_from_hunk(TICKER_HUNK)
    assert s.rule_slice(["Cotation", "103.36 € -0.23%", "Neues Fenster"], r) == ["103.36 € -0.23%"]
    assert s.rule_slice(["ganz", "andere", "Seite"], r) == []  # no match → nothing


def test_rule_matches_active_vs_inert():
    r = s.rule_from_hunk(TICKER_HUNK)
    assert s.rule_matches(["Cotation", "103.36 € -0.23%", "Neues Fenster"], r) is True   # catches
    assert s.rule_matches(["Cotation", "Neues Fenster"], r) is True                        # empty slot ok
    assert s.rule_matches(["Cotation", "irgendwas"], r) is False                           # after-ctx gone
    assert s.rule_matches(["ganz", "andere", "Seite"], r) is False                         # drifted → inert


def test_rule_from_hunk_anchors_both_sides():
    r = s.rule_from_hunk(TICKER_HUNK)
    assert r["before"] == ["Cotation"] and r["after"] == ["Neues Fenster"]
    assert r["max_gap"] == 2 + s._SLACK          # 2 added lines + slack
    assert "→" in r["sample"]               # "old -> new"
    assert r["id"] == s.rule_id(["Cotation"], ["Neues Fenster"])


def test_rule_from_hunk_needs_context_both_sides():
    assert s.rule_from_hunk(["-only removed", "+only added"]) is None  # no anchors
    assert s.rule_from_hunk([" ctx", "+added"]) is None                # no after-context


def test_apply_drops_the_slot():
    rule = s.rule_from_hunk(TICKER_HUNK)
    page = ["Header", "Cotation", "99.9 € +1.0%", "2026-07-08 10:00:00 (PARIS TIME)", "Neues Fenster", "Footer"]
    assert s.apply(page, [rule]) == ["Header", "Cotation", "Neues Fenster", "Footer"]
    # a DIFFERENT ticker value drops to the exact same result -> stable signature
    page2 = ["Header", "Cotation", "1.23 € -9%", "Neues Fenster", "Footer"]
    assert s.apply(page2, [rule]) == ["Header", "Cotation", "Neues Fenster", "Footer"]


def test_apply_is_bounded_no_runaway():
    rule = s.rule_from_hunk(TICKER_HUNK)  # max_gap = 5
    # after-context ("Neues Fenster") only appears far past the gap -> nothing dropped
    page = ["Cotation"] + [f"line{i}" for i in range(20)] + ["Neues Fenster"]
    assert s.apply(page, [rule]) == page  # unchanged: refuses to over-drop


def test_apply_handles_repeated_context():
    rule = {"before": ["Aktuelles"], "after": ["Stadtnachrichten"], "max_gap": 5}
    page = ["Aktuelles", "Wahl-Teaser", "Stadtnachrichten", "x", "Aktuelles", "Anderer Teaser", "Stadtnachrichten"]
    assert s.apply(page, [rule]) == ["Aktuelles", "Stadtnachrichten", "x", "Aktuelles", "Stadtnachrichten"]


def test_apply_drift_stops_matching_self_healing():
    rule = s.rule_from_hunk(TICKER_HUNK)
    # the anchor "Cotation" changed on the page -> rule no longer matches -> nothing dropped
    page = ["Kurs", "999 €", "Neues Fenster"]
    assert s.apply(page, [rule]) == page


def test_apply_no_rules_is_identity():
    page = ["a", "b", "c"]
    assert s.apply(page, []) == page and s.apply(page, None) == page
