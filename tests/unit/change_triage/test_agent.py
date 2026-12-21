"""Pure-logic tests for the change-triage agent: batch grouping + verdict merging.
No network — the per-batch LLM call is stubbed."""

from __future__ import annotations

from src.assistants.change_triage import agent
from src.assistants.change_triage.schema import HunkVerdict


def test_group_indices_even_split():
    assert agent.group_indices(0) == []
    assert agent.group_indices(3) == [[0, 1, 2]]
    assert agent.group_indices(5) == [[0, 1, 2, 3, 4]]
    assert agent.group_indices(7) == [[0, 1, 2, 3], [4, 5, 6]]        # 4 + 3, not 5 + 2
    assert agent.group_indices(12) == [[0, 1, 2, 3], [4, 5, 6, 7], [8, 9, 10, 11]]
    assert all(len(g) <= agent.MAX_HUNKS_PER_CALL for g in agent.group_indices(23))
    assert sum(len(g) for g in agent.group_indices(23)) == 23         # every hunk covered once


def test_triage_source_merges_batches_and_falls_back_when_persistently_omitted(monkeypatch):
    hunks = [[" ctx", f"-{i}", f"+{i}", " end"] for i in range(7)]  # 7 → two batches (4 + 3)

    def fake_batch(model_config, program, source, hs, indices, today, reminder=False, trails=None):
        # echo one verdict per index — but ALWAYS omit index 3, even on the re-judge passes.
        return [
            HunkVerdict(index=i, decision="ignore" if i % 2 == 0 else "keep", note="x")
            for i in indices if i != 3
        ]

    monkeypatch.setattr(agent, "_invoke_batch", fake_batch)
    out = agent.triage_source({"name": "P"}, {"url": "u"}, hunks, "2026-07-10")

    assert [v.index for v in out] == list(range(7))          # exactly one verdict per hunk, in order
    assert out[0].decision == "ignore" and out[1].decision == "keep"
    # never judged → safe keep + a SURFACED fallback note (not silently blank)
    assert out[3].decision == "keep" and out[3].note == agent._UNJUDGED_NOTE


def test_triage_source_re_judges_an_omitted_hunk(monkeypatch):
    hunks = [[" ctx", f"-{i}", f"+{i}", " end"] for i in range(3)]
    calls = {"n": 0}

    def fake_batch(model_config, program, source, hs, indices, today, reminder=False, trails=None):
        calls["n"] += 1
        # first pass omits index 1; the re-judge pass (reminder=True, indices=[1]) supplies it.
        return [
            HunkVerdict(index=i, decision="keep", note=f"note-{i}")
            for i in indices if not (calls["n"] == 1 and i == 1)
        ]

    monkeypatch.setattr(agent, "_invoke_batch", fake_batch)
    out = agent.triage_source({"name": "P"}, {"url": "u"}, hunks, "2026-07-10")
    assert out[1].note == "note-1" and out[1].decision == "keep"     # recovered by the re-judge
    assert calls["n"] == 2                                            # one initial + one retry


def test_triage_source_empty():
    assert agent.triage_source({"name": "P"}, {"url": "u"}, [], "2026-07-10") == []


def test_render_hunks_embeds_the_trail():
    hunks = [[" ctx", "-1-9 von 2787", "+1-9 von 2790", " end"]]
    trails = {0: [{"at": "2026-07-13T09:00:00+00:00", "lines": ["1-9 von 2789"]},
                  {"at": "2026-07-10T09:00:00+00:00", "lines": ["1-9 von 2788"]}]}
    out = agent._render_hunks(hunks, [0], trails)
    assert '<ÄNDERUNG nr="0">' in out and "</ÄNDERUNG>" in out
    assert "<VERLAUF" in out
    assert "2026-07-13: 1-9 von 2789" in out and "2026-07-10: 1-9 von 2788" in out


def test_render_hunks_without_trail_omits_the_block():
    out = agent._render_hunks([[" a", "-b", "+c"]], [0], trails={})
    assert "<VERLAUF" not in out


def test_missing_title_is_synthesized_so_ignore_rules_are_never_nameless():
    """The model occasionally omits `title` on an ignore/adopt verdict; without a fallback the stored
    rule is nameless and the curator UI shows „N Zeile(n) ignoriert". Synthesize from the category."""
    from src.assistants.change_triage.schema import HunkVerdict

    assert HunkVerdict(index=0, decision="ignore", category="widget", title=None, note="n").title == "Live-Widget / Zähler"
    assert HunkVerdict(index=1, decision="ignore", category=None, title="  ", note="n").title == "Wiederkehrende Änderung"
    assert HunkVerdict(index=2, decision="adopt", category=None, title=None, note="n").title == "Einmalige Änderung"
    # a real title is preserved; keep gets a generic fallback (title is now required)
    assert HunkVerdict(index=3, decision="ignore", category="widget", title="Trefferzähler", note="n").title == "Trefferzähler"
    assert HunkVerdict(index=4, decision="keep", note="n").title == "Zu prüfende Änderung"
    # robustness: an unknown decision → safe keep; an unknown category → None (never sinks the batch)
    assert HunkVerdict(index=5, decision="IGNORE", category="widgets", title="X", note="n").decision == "ignore"
    assert HunkVerdict(index=6, decision="wat", title="X", note="n").decision == "keep"
    assert HunkVerdict(index=7, decision="keep", category="widget", title="X", note="n").category is None


def test_empty_category_string_does_not_sink_the_verdict():
    """Regression: the model emits category="" for the "leave empty" case on keep. An empty string
    is not a valid IgnoreCategory literal, and without coercion it fails validation of the WHOLE
    TriageResult — discarding every verdict and dropping the source to _UNJUDGED_NOTE."""
    from src.assistants.change_triage.schema import TriageResult

    r = TriageResult(verdicts=[
        {"category": "", "decision": "keep", "index": 0, "note": "x", "title": "y"},
        {"category": "LEER", "decision": "keep", "index": 1, "note": "x", "title": "y"},
        {"category": "widget", "decision": "ignore", "index": 2, "note": "x", "title": "y"},
    ])
    assert [v.category for v in r.verdicts] == [None, None, "widget"]
    assert [v.decision for v in r.verdicts] == ["keep", "keep", "ignore"]
