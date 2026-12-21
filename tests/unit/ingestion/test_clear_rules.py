"""repo.clear_suppression_rules: wipe all rules + agent triage state for a dataset, resurfacing
suppressed diffs (dev / agent re-evaluation). Keeps content; dry-run writes nothing."""

from __future__ import annotations

from src.ingestion import repo
from tests.unit.freshness.test_worker import _FakeSB


def _sb(monkeypatch):
    prog = {"id": "p1", "dataset": "scraped"}
    # a rule suppressing the X→Y change; anchor/last differ only there
    row = {"id": "s1", "program_id": "p1", "url": "http://x/a", "source_type": "html",
           "anchor_content": "A\nX\nEnde", "last_content": "A\nY\nEnde", "anchor_sig": "a",
           "history": [{"at": "t", "sig": "a"}],
           "ignore_rules": [{"id": "r1", "before": ["A"], "after": ["Ende"], "max_gap": 3}],
           "triage_dismissed": ["r0"], "triage_sig": "sig1", "triage_keep_notes": {"k": "n"}}
    sb = _FakeSB(store={"funding_programs": [prog], "program_source_freshness": [row]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    return sb


def _src_updates(sb):
    return [p for (t, op, p) in sb.ops if t == "program_source_freshness" and op == "update"]


def test_clear_resurfaces_diff_and_wipes_triage_state(monkeypatch):
    sb = _sb(monkeypatch)
    res = repo.clear_suppression_rules("scraped")
    assert res == {"programs": 1, "sources": 1, "rules": 1, "revisions": 0, "baselines": 0}
    ups = _src_updates(sb)
    rule_upd = next(p for p in ups if "ignore_rules" in p)
    assert rule_upd["ignore_rules"] == []            # rule gone
    assert rule_upd["status"] == "changed"           # X vs Y diffs again (resurfaced)
    triage_upd = next(p for p in ups if "triage_dismissed" in p)
    assert triage_upd["triage_dismissed"] == [] and triage_upd["triage_sig"] is None
    assert triage_upd["triage_keep_notes"] == {}
    assert triage_upd["adopted_log"] == []           # adopt audit wiped for a clean re-eval
    assert triage_upd["rescrape_log"] == []          # rescraper „Bearbeitete Änderungen" wiped too
    assert "content_snapshots" not in triage_upd      # …but the recurrence trail is KEPT


def test_clear_triggers_on_adopted_log_only(monkeypatch):
    # a source with no rules/triage_sig but a non-empty adopted_log still counts as state to clear.
    prog = {"id": "p1", "dataset": "scraped"}
    row = {"id": "s1", "program_id": "p1", "url": "http://x/a", "source_type": "html",
           "anchor_content": "A", "last_content": "A", "history": [], "ignore_rules": [],
           "adopted_log": [{"at": "t", "by": "agent", "before": ["x"], "after": ["y"]}]}
    sb = _FakeSB(store={"funding_programs": [prog], "program_source_freshness": [row]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    res = repo.clear_suppression_rules("scraped")
    assert res["sources"] == 1
    assert next(p for p in _src_updates(sb) if "adopted_log" in p)["adopted_log"] == []


def test_clear_dry_run_counts_without_writing(monkeypatch):
    sb = _sb(monkeypatch)
    res = repo.clear_suppression_rules("scraped", dry_run=True)
    assert res == {"programs": 1, "sources": 1, "rules": 1, "revisions": 0, "baselines": 0}
    assert _src_updates(sb) == []                     # nothing written


def test_clear_skips_sources_without_state(monkeypatch):
    prog = {"id": "p1", "dataset": "scraped"}
    clean = {"id": "s1", "program_id": "p1", "url": "http://x/a", "ignore_rules": [],
             "triage_dismissed": [], "triage_keep_notes": {}}
    sb = _FakeSB(store={"funding_programs": [prog], "program_source_freshness": [clean]})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    res = repo.clear_suppression_rules("scraped")
    assert res == {"programs": 0, "sources": 0, "rules": 0, "revisions": 0, "baselines": 0}
    assert _src_updates(sb) == []


# --- „Änderungsverlauf" (revisions) --------------------------------------------------------
# The history is an AUDIT trail, not agent state, so a re-evaluation keeps it. When it IS
# wiped the current description must be re-laid as the baseline — otherwise the next change
# has no predecessor to diff against and renders as plain text with no revert (the bug that
# made a rescrape look like it had changed nothing).

def test_clear_keeps_the_revision_history_by_default(monkeypatch):
    sb = _sb(monkeypatch)
    sb.store["funding_program_revisions"] = [{"id": "r1", "program_id": "p1"}]
    res = repo.clear_suppression_rules("scraped")
    assert res["revisions"] == 0 and res["baselines"] == 0
    assert not [op for (t, op, _) in sb.ops if t == "funding_program_revisions"]


def test_clear_revisions_wipes_then_relays_the_baseline(monkeypatch):
    sb = _sb(monkeypatch)
    sb.store["funding_programs"][0]["description"] = "## Kurzbeschreibung\nAktueller Stand"
    sb.store["funding_program_revisions"] = [{"id": "r1", "program_id": "p1"}]
    written = []
    monkeypatch.setattr(repo, "_record_revision", lambda *a, **k: written.append((a, k)))

    res = repo.clear_suppression_rules("scraped", clear_revisions=True)

    assert res["revisions"] == 1 and res["baselines"] == 1
    assert "delete" in [op for (t, op, _) in sb.ops if t == "funding_program_revisions"]
    (pid, desc, origin, *_), _kw = written[0]
    assert pid == "p1" and origin == "baseline"
    assert desc == "## Kurzbeschreibung\nAktueller Stand"   # the CURRENT text is the new floor


def test_clear_revisions_dry_run_writes_nothing(monkeypatch):
    sb = _sb(monkeypatch)
    sb.store["funding_program_revisions"] = [{"id": "r1", "program_id": "p1"}]
    written = []
    monkeypatch.setattr(repo, "_record_revision", lambda *a, **k: written.append(a))
    res = repo.clear_suppression_rules("scraped", dry_run=True, clear_revisions=True)
    assert res["revisions"] == 1 and res["baselines"] == 0
    assert written == []
    assert "delete" not in [op for (t, op, _) in sb.ops if t == "funding_program_revisions"]


def test_ensure_baseline_revisions_fills_only_empty_histories(monkeypatch):
    progs = [{"id": "p1", "dataset": "d", "description": "Text A"}]
    sb = _FakeSB(store={"funding_programs": progs, "funding_program_revisions": []})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    written = []
    monkeypatch.setattr(repo, "_record_revision", lambda *a, **k: written.append(a))

    assert repo.ensure_baseline_revisions("d") == {"programs": 1, "written": 1}
    assert written[0][1] == "Text A" and written[0][2] == "baseline"

    # second run: the program now HAS a revision → nothing more is written (idempotent)
    written.clear()
    sb.store["funding_program_revisions"] = [{"program_id": "p1"}]
    assert repo.ensure_baseline_revisions("d") == {"programs": 1, "written": 0}
    assert written == []


def test_ensure_baseline_revisions_skips_programs_without_description(monkeypatch):
    sb = _FakeSB(store={"funding_programs": [{"id": "p1", "dataset": "d", "description": None}],
                        "funding_program_revisions": []})
    monkeypatch.setattr(repo, "_client", lambda: sb)
    written = []
    monkeypatch.setattr(repo, "_record_revision", lambda *a, **k: written.append(a))
    assert repo.ensure_baseline_revisions("d") == {"programs": 1, "written": 0}
    assert written == []   # no text = no floor to record
