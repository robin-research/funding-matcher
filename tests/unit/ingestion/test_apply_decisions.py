"""Batch per-hunk decisions (repo.apply_source_decisions): ignore = rule, adopt = splice into the
anchor, leave = stay flagged. Robustness: position-based hunk identity, optimistic base-sig lock,
per-hunk composite anchor. See docs/curator-change-review.md."""

from __future__ import annotations

import pytest

from src.freshness import diff as d
from src.freshness import worker as w
from src.ingestion import repo
from tests.unit.freshness.test_worker import _FakeSB

SEP = ["s1", "s2", "s3", "s4", "s5"]  # ≥ 2*context+1 so the 4 changes stay separate hunks


def _doc(v1, v2, v3, v4):
    return "\n".join(["Titel", v1, *SEP, v2, *SEP, v3, *SEP, v4, "Ende"])


ANCHOR = _doc("Nutzer 1234", "foerdert Vereine", "Frist 31.12.2025", "Betrag 50000")
LAST = _doc("Nutzer 1240", "unterstuetzt Vereine", "Frist 30.06.2026", "Betrag 30000")


def _sb(monkeypatch, anchor=ANCHOR, last=LAST, rules=None):
    row = {"id": "s1", "program_id": "p1", "url": "http://x/a", "source_type": "html",
           "anchor_content": anchor, "last_content": last, "anchor_sig": "A0",
           "history": [{"at": "t0", "sig": "A0"}], "ignore_rules": rules or []}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    return sb


def _src_update(sb):
    ups = [p for (t, op, p) in sb.ops if t == "program_source_freshness" and op == "update"]
    return next(p for p in ups if "ignore_rules" in p)


def _base_sig(anchor=ANCHOR, last=LAST, rules=None):
    return d.diff_sig(d.interpret("html", anchor, last, rules or [])["diff"])


def _idx(substr, anchor=ANCHOR, last=LAST, rules=None):
    """Index of the hunk whose body mentions `substr` — decisions are position-based."""
    hunks = d.structured_hunks(anchor, last, rules or [])
    for i, h in enumerate(hunks):
        if any(substr in ln for ln in h["body"]):
            return i
    raise AssertionError(f"no hunk with {substr!r}")


def test_four_hunk_partial_accept(monkeypatch):
    # H1 recurring → ignore (rule); H2 + H3 → adopt; H4 → leave (still verifying).
    sb = _sb(monkeypatch)
    decisions = [
        {"index": _idx("Nutzer"), "action": "ignore"},
        {"index": _idx("Vereine"), "action": "adopt"},
        {"index": _idx("Frist"), "action": "adopt"},
    ]
    res = repo.apply_source_decisions("p1", "http://x/a", _base_sig(), decisions)
    assert res == {"ok": True, "adopted": 2, "ignored": 1, "changed": True}

    upd = _src_update(sb)
    assert len(upd["ignore_rules"]) == 1                 # H1 became a rule
    assert upd["status"] == "changed"                    # H4 remains
    # grid reset + seeded as SETTLED (A + K·B → „ABBB") so re-checking won't flicker it to Aktuell
    hist = upd["history"]
    assert len(hist) == 1 + w._SETTLE_K
    assert hist[0]["sig"] == upd["anchor_sig"]           # baseline 'A'
    assert len({e["sig"] for e in hist[1:]}) == 1 and hist[-1]["sig"] != upd["anchor_sig"]  # settled 'B'

    # the new anchor adopted H2/H3 but kept H4 → diffing it vs current shows ONLY H4.
    new_anchor = upd["anchor_content"]
    remaining = d.interpret("html", new_anchor, LAST, upd["ignore_rules"])
    changed_lines = [ln for ln in remaining["diff"] if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
    assert any("Betrag" in ln for ln in changed_lines)   # H4 still flagged
    assert not any("Vereine" in ln or "Frist" in ln for ln in changed_lines)  # H2/H3 adopted
    assert "unterstuetzt Vereine" in new_anchor and "30.06.2026" in new_anchor  # current values adopted
    assert "Betrag 50000" in new_anchor                  # H4 NOT adopted (old value kept)


def test_adopt_all_clears_the_source(monkeypatch):
    sb = _sb(monkeypatch)
    hunks = d.structured_hunks(ANCHOR, LAST, [])
    decisions = [{"index": i, "action": "adopt"} for i in range(len(hunks))]
    res = repo.apply_source_decisions("p1", "http://x/a", _base_sig(), decisions)
    assert res["changed"] is False
    upd = _src_update(sb)
    assert upd["status"] is None                          # nothing differs → Aktuell
    assert len(upd["history"]) == 1                        # just the new baseline


def test_stale_base_sig_conflicts(monkeypatch):
    _sb(monkeypatch)
    with pytest.raises(repo.SourceDiffConflict):
        repo.apply_source_decisions("p1", "http://x/a", "deadbeefdeadbeef",
                                    [{"index": 0, "action": "adopt"}])


def test_repeated_identical_change_adopts_only_the_picked_position(monkeypatch):
    # two hunks change the SAME text „Ja"→„Nein" in different places; adopting one must not touch
    # the other (identity is position, not text).
    anchor = _doc("Ja", "keep-a", "Ja", "keep-b")
    last = _doc("Nein", "keep-a", "Nein", "keep-b")
    sb = _sb(monkeypatch, anchor=anchor, last=last)
    hunks = d.structured_hunks(anchor, last, [])
    ja_hunks = [i for i, h in enumerate(hunks) if any("Ja" in ln for ln in h["body"])]
    assert len(ja_hunks) == 2
    repo.apply_source_decisions("p1", "http://x/a", _base_sig(anchor, last),
                                [{"index": ja_hunks[0], "action": "adopt"}])
    new_anchor = _src_update(sb)["anchor_content"].splitlines()
    assert new_anchor.count("Nein") == 1 and new_anchor.count("Ja") == 1  # exactly one adopted


# --------------------------------------------------------------------------------------------------
# Adoption edge cases: the splice must be order-independent (same hash regardless of the order hunks
# are accepted), position-exact, and correct for additions / deletions / edges / rule-suppressed
# neighbours. Adopt = "make the anchor equal `last` at this region"; disjoint regions commute.
# --------------------------------------------------------------------------------------------------

def _last_src_update(sb):
    ups = [p for (t, op, p) in sb.ops if t == "program_source_freshness" and op == "update" and "ignore_rules" in p]
    return ups[-1]


def _persist(sb):
    """Fold the recorded source update back into the fake store, so a NEXT call (a separate
    per-hunk click) reads the just-written anchor — the DB round-trip the real UI does."""
    sb.store["program_source_freshness"][0].update(_last_src_update(sb))


def test_adopt_decision_order_is_irrelevant_to_result(monkeypatch):
    # Accepting the three hunks in one order vs the reverse must yield byte-identical anchors — the
    # code processes hunks in positional order regardless of the decision list order.
    picks = ["Vereine", "Frist", "Betrag"]
    sb1 = _sb(monkeypatch)
    repo.apply_source_decisions("p1", "http://x/a", _base_sig(),
                                [{"index": _idx(s), "action": "adopt"} for s in picks])
    a1 = _src_update(sb1)["anchor_content"]

    sb2 = _sb(monkeypatch)
    repo.apply_source_decisions("p1", "http://x/a", _base_sig(),
                                [{"index": _idx(s), "action": "adopt"} for s in reversed(picks)])
    a2 = _src_update(sb2)["anchor_content"]
    assert a1 == a2                                  # order of the batch does not move the result


def test_adopt_sequential_clicks_match_one_batch(monkeypatch):
    # Two separate per-hunk clicks (each re-locked by its own base_sig against the evolving anchor)
    # must land on the SAME anchor as accepting both at once.
    sb_batch = _sb(monkeypatch)
    repo.apply_source_decisions("p1", "http://x/a", _base_sig(),
                                [{"index": _idx("Vereine"), "action": "adopt"},
                                 {"index": _idx("Frist"), "action": "adopt"}])
    batch_anchor = _src_update(sb_batch)["anchor_content"]

    sb = _sb(monkeypatch)
    repo.apply_source_decisions("p1", "http://x/a", _base_sig(),
                                [{"index": _idx("Vereine"), "action": "adopt"}])
    _persist(sb)                                     # DB now holds the anchor after click #1
    a1 = sb.store["program_source_freshness"][0]["anchor_content"]
    base2 = d.diff_sig(d.interpret("html", a1, LAST, [])["diff"])
    repo.apply_source_decisions("p1", "http://x/a", base2,
                                [{"index": _idx("Frist", anchor=a1), "action": "adopt"}])
    assert _last_src_update(sb)["anchor_content"] == batch_anchor


def test_adopt_addition_only_hunk(monkeypatch):
    anchor = "\n".join(["A", "B", "C"])
    last = "\n".join(["A", "B", "NEU1", "NEU2", "C"])            # two lines inserted
    sb = _sb(monkeypatch, anchor=anchor, last=last)
    res = repo.apply_source_decisions("p1", "http://x/a", _base_sig(anchor, last),
                                      [{"index": 0, "action": "adopt"}])
    assert res["changed"] is False
    assert _src_update(sb)["anchor_content"] == last            # inserted lines now in the anchor


def test_adopt_deletion_only_hunk(monkeypatch):
    anchor = "\n".join(["A", "B", "WEG1", "WEG2", "C"])
    last = "\n".join(["A", "B", "C"])                            # two lines removed
    sb = _sb(monkeypatch, anchor=anchor, last=last)
    res = repo.apply_source_decisions("p1", "http://x/a", _base_sig(anchor, last),
                                      [{"index": 0, "action": "adopt"}])
    assert res["changed"] is False
    assert _src_update(sb)["anchor_content"] == last            # removed lines dropped from anchor


def test_adopt_change_at_page_start(monkeypatch):
    # first line changes → no before-context (a rule could not anchor it), but adopt is positional.
    anchor = "\n".join(["ALT", "B", "C"])
    last = "\n".join(["NEU", "B", "C"])
    sb = _sb(monkeypatch, anchor=anchor, last=last)
    res = repo.apply_source_decisions("p1", "http://x/a", _base_sig(anchor, last),
                                      [{"index": 0, "action": "adopt"}])
    assert res["changed"] is False and _src_update(sb)["anchor_content"] == last


def test_adopt_change_at_page_end(monkeypatch):
    anchor = "\n".join(["A", "B", "ALT"])
    last = "\n".join(["A", "B", "NEU"])
    sb = _sb(monkeypatch, anchor=anchor, last=last)
    res = repo.apply_source_decisions("p1", "http://x/a", _base_sig(anchor, last),
                                      [{"index": 0, "action": "adopt"}])
    assert res["changed"] is False and _src_update(sb)["anchor_content"] == last


def test_adjacent_changes_are_one_hunk_and_adopt_together(monkeypatch):
    # two changes on CONSECUTIVE lines collapse into a single hunk (difflib grouping) — you cannot
    # accept one without the other, and adopting that hunk clears both.
    anchor = "\n".join(["Kopf", "x1", "x2", "Fuss"])
    last = "\n".join(["Kopf", "y1", "y2", "Fuss"])
    sb = _sb(monkeypatch, anchor=anchor, last=last)
    hunks = d.structured_hunks(anchor, last, [])
    assert len(hunks) == 1                                       # neighbours merge
    res = repo.apply_source_decisions("p1", "http://x/a", _base_sig(anchor, last),
                                      [{"index": 0, "action": "adopt"}])
    assert res["changed"] is False and _src_update(sb)["anchor_content"] == last


def test_adopt_leaves_untouched_neighbour_at_its_old_value(monkeypatch):
    # accept ONE hunk; the neighbouring changed region must keep its OLD (anchor) value and stay
    # flagged — no bleed across the disjoint splice boundary.
    sb = _sb(monkeypatch)
    repo.apply_source_decisions("p1", "http://x/a", _base_sig(),
                                [{"index": _idx("Frist"), "action": "adopt"}])
    new_anchor = _src_update(sb)["anchor_content"]
    assert "Frist 30.06.2026" in new_anchor                      # adopted (current)
    assert "Betrag 50000" in new_anchor                          # neighbour kept OLD value
    assert "foerdert Vereine" in new_anchor                      # neighbour kept OLD value
    assert _src_update(sb)["status"] == "changed"                # neighbours still differ


def test_adopt_preserves_rule_suppressed_lines(monkeypatch):
    # a recurring counter is already suppressed by a rule (so it is NOT a hunk). Accepting a REAL
    # change elsewhere must keep the suppressed line in the anchor and leave the rule working — the
    # source then clears because the only visible hunk was adopted.
    anchor = _doc("Zaehler 100", "gleich-a", "gleich-b", "Betrag 50000")
    last = _doc("Zaehler 101", "gleich-a", "gleich-b", "Betrag 30000")
    # derive the counter rule from its own hunk, then diff WITH that rule active
    from src.freshness.suppress import rule_from_hunk
    counter_hunk = d.structured_hunks(anchor, last, [])[
        _idx("Zaehler", anchor=anchor, last=last)]["body"]
    rule = rule_from_hunk(counter_hunk)
    assert rule is not None
    sb = _sb(monkeypatch, anchor=anchor, last=last, rules=[rule])

    base = d.diff_sig(d.interpret("html", anchor, last, [rule])["diff"])
    betrag = _idx("Betrag", anchor=anchor, last=last, rules=[rule])
    res = repo.apply_source_decisions("p1", "http://x/a", base,
                                      [{"index": betrag, "action": "adopt"}])
    assert res["changed"] is False                               # counter suppressed + Betrag adopted
    new_anchor = _src_update(sb)["anchor_content"]
    assert "Zaehler 100" in new_anchor                           # suppressed line NOT lost
    assert "Betrag 30000" in new_anchor                          # real change adopted
    assert _src_update(sb)["status"] is None                     # → Aktuell


# --- ignore self-heal (rule + adopt residual) + adopted_log ---------------------------------------

def test_ignore_unanchorable_hunk_still_clears(monkeypatch):
    # a change at the very start can't be anchored → no rule is possible. The OLD behaviour left it
    # pending forever; now the ignored hunk is spliced into the anchor so it clears. Not logged as
    # an adopt (an ignore shows as a rule; here there simply is no rule).
    anchor, last = "ALT\nB\nC", "NEU\nB\nC"
    sb = _sb(monkeypatch, anchor=anchor, last=last)
    res = repo.apply_source_decisions("p1", "http://x/a", _base_sig(anchor, last),
                                      [{"index": 0, "action": "ignore"}])
    assert res == {"ok": True, "adopted": 0, "ignored": 0, "changed": False}
    upd = _src_update(sb)
    assert upd["anchor_content"] == last and not upd["ignore_rules"] and upd["adopted_log"] == []


def test_ignore_anchorable_hunk_adds_rule_and_clears_that_hunk(monkeypatch):
    # ignoring one hunk creates its rule (future recurrence) AND clears it now; it is NOT written to
    # adopted_log (ignores are audited as rules). Other hunks stay flagged.
    sb = _sb(monkeypatch)
    repo.apply_source_decisions("p1", "http://x/a", _base_sig(),
                                [{"index": _idx("Nutzer"), "action": "ignore"}])
    upd = _src_update(sb)
    assert len(upd["ignore_rules"]) == 1                       # rule for the future
    assert "Nutzer 1240" in upd["anchor_content"]              # current spliced in → hunk cleared
    assert upd["adopted_log"] == []                            # ignore is not an adopt
    assert upd["status"] == "changed"                          # Vereine/Frist/Betrag remain


def test_adopt_writes_adopted_log_entry(monkeypatch):
    sb = _sb(monkeypatch)
    repo.apply_source_decisions("p1", "http://x/a", _base_sig(),
                                [{"index": _idx("Frist"), "action": "adopt"}])
    log = _src_update(sb)["adopted_log"]
    assert len(log) == 1
    e = log[0]
    assert e["by"] == "user" and e["region_key"]
    assert any("31.12.2025" in ln for ln in e["before"]) and any("30.06.2026" in ln for ln in e["after"])
    # the full hunk body (with context) is stored so the UI can show a contextual diff
    assert any(ln.startswith(" ") for ln in e["body"]) and "-Frist 31.12.2025" in e["body"]
