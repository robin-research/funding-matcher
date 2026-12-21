"""Unit tests for the change interpreter (src/freshness/diff.py). Pure, no I/O."""

from __future__ import annotations

from src.freshness import diff


def test_unchanged():
    assert diff.interpret("html", "X", "X")["verdict"] == "unchanged"
    assert diff.interpret("html", "", None)["verdict"] == "unchanged"


def test_html_shows_git_style_line_diff_without_judgement():
    r = diff.interpret("html", "Zeile A\nZeile B\nZeile C", "Zeile A\nZeile X\nZeile C")
    assert r["verdict"] == "changed"
    changed = [ln for ln in r["diff"] if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
    assert "-Zeile B" in changed and "+Zeile X" in changed


def test_split_hunks_multi_hunk():
    # a diff with two separated changes → two hunk bodies; headers dropped, prefixes kept.
    anchor = "\n".join(["A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K"])
    last = "\n".join(["A", "B", "X", "D", "E", "F", "G", "H", "Y", "J", "K"])
    d = diff.interpret("html", anchor, last)["diff"]
    hunks = diff.split_hunks(d)
    assert len(hunks) == 2
    assert "-C" in hunks[0] and "+X" in hunks[0]
    assert "-I" in hunks[1] and "+Y" in hunks[1]
    # every body line carries a diff prefix; no @@ / file-header lines leak in
    assert all(ln[:1] in (" ", "-", "+") for h in hunks for ln in h)


def test_split_hunks_single_and_empty():
    d = diff.interpret("html", "A\nB\nC", "A\nX\nC")["diff"]
    assert len(diff.split_hunks(d)) == 1
    assert diff.split_hunks([]) == []


def test_pdf_size_change_is_substantive():
    r = diff.interpret("pdf", diff.pdf_snapshot(100_000, "shaA"), diff.pdf_snapshot(135_000, "shaB"))
    assert r["verdict"] == "substantive" and "KB" in r["summary"]


def test_pdf_same_size_but_different_bytes_is_substantive():
    # same size, different byte hash → a real content edit (no longer dismissed as cosmetic)
    r = diff.interpret("pdf", diff.pdf_snapshot(100_000, "shaA"), diff.pdf_snapshot(100_000, "shaB"))
    assert r["verdict"] == "substantive"


def test_pdf_identical_is_unchanged():
    # same bytes re-served (timestamp not tracked) → identical snapshot → unchanged
    snap = diff.pdf_snapshot(100_000, "shaA")
    assert diff.interpret("pdf", snap, snap)["verdict"] == "unchanged"


# --- region_trail / region_key: the change-triage agent's recurring-vs-one-time signal ----------

def _snap(at, content):
    from src.freshness import worker as w
    return {"at": at, "sig": w._sha16(content), "content": content}


def _hunk(anchor, last):
    return diff.split_hunks(diff.interpret("html", anchor, last)["diff"])[0]


def test_region_trail_follows_a_recurring_value():
    # a counter between two stable anchors; snapshots show it taking a DIFFERENT value each check.
    doc = lambda n: f"Kopf\nAnker\n{n}\nEnde"
    anchor, last = doc("100"), doc("103")
    snaps = [_snap("t1", doc("100")), _snap("t2", doc("101")),
             _snap("t3", doc("102")), _snap("t4", doc("103"))]
    trail = diff.region_trail(_hunk(anchor, last), snaps, max_examples=3)
    vals = ["".join(e["lines"]) for e in trail]
    assert vals == ["102", "101", "100"]          # newest-first, current (103) excluded, capped to 3


def test_region_trail_empty_when_unanchorable():
    # change at the very start → no before-anchor → no spot to follow.
    anchor, last = "OLD\nB\nC", "NEW\nB\nC"
    snaps = [_snap("t1", "OLD\nB\nC"), _snap("t2", "MID\nB\nC")]
    assert diff.region_trail(_hunk(anchor, last), snaps) == []


def test_region_trail_skips_snapshots_missing_the_anchor():
    doc = lambda n: f"Kopf\nAnker\n{n}\nEnde"
    anchor, last = doc("100"), doc("102")
    snaps = [{"at": "t0", "sig": "x", "content": "ganz\nandere\nSeite"},   # anchors absent → skip
             _snap("t1", doc("101"))]
    trail = diff.region_trail(_hunk(anchor, last), snaps)
    assert [e["at"] for e in trail] == ["t1"] and "".join(trail[0]["lines"]) == "101"


def test_region_trail_stable_value_reads_as_not_recurring():
    # region changed once (anchor 100 → 200) and STUCK: every snapshot reads 200 == current → the
    # only non-current past value is the original; a caller sees no variation → one-time.
    doc = lambda n: f"Kopf\nAnker\n{n}\nEnde"
    anchor, last = doc("100"), doc("200")
    snaps = [_snap("t1", doc("200")), _snap("t2", doc("200")), _snap("t3", doc("200"))]
    assert diff.region_trail(_hunk(anchor, last), snaps) == []   # all snapshots == current → skipped


def test_region_key_matches_rule_id_and_is_none_when_unanchorable():
    from src.freshness.suppress import rule_from_hunk
    h = _hunk("Kopf\nAnker\n100\nEnde", "Kopf\nAnker\n103\nEnde")
    assert diff.region_key(h) == rule_from_hunk(h)["id"]
    assert diff.region_key(["-OLD", "+NEW", " B"]) is None       # no before-context


# --- PDF: extracted text diffs like HTML; unreadable PDFs stay byte snapshots -------------------

SNAP_A = "len=1000;sha=aaaaaaaaaaaaaaaa"
SNAP_B = "len=2048;sha=bbbbbbbbbbbbbbbb"


def test_is_pdf_snapshot_distinguishes_representations():
    assert diff.is_pdf_snapshot(SNAP_A) and diff.is_pdf_snapshot("len=5;sha=ff")
    assert diff.is_pdf_snapshot("len=1000")                 # sha optional
    assert not diff.is_pdf_snapshot("Foerderrichtlinie 2026\nAntragsfrist 30.06.")
    assert not diff.is_pdf_snapshot("") and not diff.is_pdf_snapshot(None)


def test_pdf_with_extracted_text_gets_a_real_line_diff():
    # the whole point: a readable PDF is diffed like HTML, so the curator sees WHAT changed.
    a = "Foerderrichtlinie\nAntragsfrist 31.12.2025\nBetrag 50000"
    b = "Foerderrichtlinie\nAntragsfrist 30.06.2026\nBetrag 50000"
    r = diff.interpret("pdf", a, b)
    assert r["verdict"] == "changed" and r["summary"] == "Inhalt geändert"
    changed = [ln for ln in r["diff"] if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
    assert "-Antragsfrist 31.12.2025" in changed and "+Antragsfrist 30.06.2026" in changed


def test_pdf_text_respects_ignore_rules():
    # suppression works on PDF text too — a rule-only change reads unchanged (as for HTML).
    a = "Kopf\nAnker\nStand: 01.2025\nEnde"
    b = "Kopf\nAnker\nStand: 07.2026\nEnde"
    rule = {"id": "r1", "before": ["Kopf", "Anker"], "after": ["Ende"], "max_gap": 4}
    assert diff.interpret("pdf", a, b, [rule])["verdict"] == "unchanged"


def test_unreadable_pdf_keeps_the_byte_snapshot_behaviour():
    r = diff.interpret("pdf", SNAP_A, SNAP_B)
    assert r["verdict"] == "substantive" and r["diff"] == []
    assert r["summary"].startswith("Datei geändert (")     # size delta still reported
    assert diff.interpret("pdf", SNAP_A, SNAP_A)["verdict"] == "unchanged"


def test_pdf_representation_flip_never_produces_a_garbage_diff():
    # text ⇄ byte snapshot are incomparable (a text PDF replaced by a scan). The worker re-baselines
    # on the flip; interpret must not diff a hash against page text in the meantime.
    text = "Foerderrichtlinie\nAntragsfrist 30.06.2026"
    assert diff.interpret("pdf", SNAP_A, text) == {"verdict": "unchanged", "summary": "", "diff": []}
    assert diff.interpret("pdf", text, SNAP_A) == {"verdict": "unchanged", "summary": "", "diff": []}


def _lines(n, tag):
    return "\n".join(f"{tag}{i}" for i in range(n))


def test_major_change_flags_a_full_replacement_but_not_an_addition():
    # A redesign/hijack DELETES most of the known-good content → major.
    assert diff.interpret("html", _lines(20, "old"), _lines(20, "new"), [])["major"] is True
    # A big ADDITION (e.g. a news section) deletes nothing → NOT major (the key requirement).
    grown = _lines(20, "old") + "\n" + _lines(20, "news")
    assert diff.interpret("html", _lines(20, "old"), grown, [])["major"] is False
    # Removing one small section is a normal edit, not major.
    trimmed = "\n".join(f"old{i}" for i in range(20) if i >= 4)   # drop 4 of 20 → 20% deletion
    assert diff.interpret("html", _lines(20, "old"), trimmed, [])["major"] is False


def test_major_change_respects_the_absolute_floor():
    # A tiny page fully replaced is below the min-lines floor → not flagged as a "major" redesign.
    assert diff.interpret("html", _lines(5, "old"), _lines(5, "new"), [])["major"] is False
