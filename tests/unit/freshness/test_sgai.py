"""No-network unit tests for inline SGAI rendering (docs/freshness-detection.md).

Covers render_and_store's success / failure / give-up branches via the fake Supabase
client. SGAI itself is stubbed. The inline escalation *decision* (worker._check_source) is
tested in test_worker.py.
"""

from __future__ import annotations

from src.freshness import sgai, worker as w
from tests.unit.freshness.test_worker import _FakeSB

NOW = "2026-07-06T12:00:00+00:00"


def _row(url="http://x/js", failures=0, anchor=None):
    return {"program_id": "p1", "url": url, "history": [], "sgai_failures": failures,
            "anchor_sig": anchor}


def test_render_success_anchors_and_tracks(monkeypatch):
    monkeypatch.setattr(sgai, "_render", lambda url: ("Gerenderter Inhalt " * 60, "", False))
    sb = _FakeSB(store={"program_source_freshness": []})
    status = sgai.render_and_store(sb, "p1", "http://x/js", _row(), NOW)
    up = sb.source_upsert()
    assert status == "ok"
    assert up["method"] == "sgai" and up["check_mode"] == "sgai"
    assert up["anchor_sig"] and up["status"] is None and up["sgai_failures"] == 0


def test_render_reanchors_on_html_to_sgai_transition(monkeypatch):
    monkeypatch.setattr(sgai, "_render", lambda url: ("Neuer Markdown Inhalt " * 60, "", False))
    # source was previously readable as plain HTML (method 'direct') with an old HTML anchor;
    # a Markdown hash can never equal that, so the switch must re-anchor (not read 'changed').
    row = {"program_id": "p1", "url": "http://x/js", "history": [{"at": "t", "sig": "htmlA"}],
           "anchor_sig": "htmlA", "method": "direct", "sgai_failures": 0}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    status = sgai.render_and_store(sb, "p1", "http://x/js", row, NOW)
    up = sb.source_upsert()
    assert status == "ok" and up["method"] == "sgai"
    assert up["anchor_sig"] == up["last_sig"] and len(up["history"]) == 1  # fresh anchor + history


def test_hard_render_failure_counts_then_gives_up(monkeypatch):
    # rendered but unusably thin = a HARD failure → counts toward give-up
    monkeypatch.setattr(sgai, "_render", lambda url: (None, "SGAI: zu wenig Inhalt", True))
    monkeypatch.setattr(w, "_SGAI_MAX_FAILURES", 3)
    sb = _FakeSB(store={"program_source_freshness": []})
    sgai.render_and_store(sb, "p1", "http://x/js", _row(failures=2), NOW)  # 3rd hard failure trips it
    up = sb.source_upsert()
    assert up["sgai_failures"] == 3 and up["check_mode"] == "manual"
    assert up["status"] == "unverifiable"


def test_hard_render_failure_below_threshold_stays_sgai(monkeypatch):
    monkeypatch.setattr(sgai, "_render", lambda url: (None, "SGAI: zu wenig Inhalt", True))
    monkeypatch.setattr(w, "_SGAI_MAX_FAILURES", 3)
    sb = _FakeSB(store={"program_source_freshness": []})
    sgai.render_and_store(sb, "p1", "http://x/js", _row(failures=0), NOW)
    up = sb.source_upsert()
    assert up["sgai_failures"] == 1 and up["check_mode"] == "sgai"


def test_transient_render_failure_does_not_burn_the_budget(monkeypatch):
    # an API/network/rate-limit error is TRANSIENT → must NOT increment failures or retire the page;
    # it keeps the current track and retries next sweep.
    monkeypatch.setattr(sgai, "_render", lambda url: (None, "SGAI-Fehler", False))
    monkeypatch.setattr(w, "_SGAI_MAX_FAILURES", 3)
    sb = _FakeSB(store={"program_source_freshness": []})
    sgai.render_and_store(sb, "p1", "http://x/js", _row(failures=2), NOW)  # would trip give-up if counted
    up = sb.source_upsert()
    assert up["sgai_failures"] == 2 and up["check_mode"] == "sgai"  # unchanged, still auto-checked
    assert up["status"] == "unverifiable"


def test_sgai_renders_are_gated_to_the_concurrency_cap(monkeypatch):
    # Under the pool, many JS sources could escalate at once; the global SGAI gate must keep
    # concurrent renders ≤ the cap (default 1) so a shared account rate limit isn't tripped.
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    live = {"n": 0, "max": 0}
    lock = threading.Lock()

    def fake_render(url):
        with lock:
            live["n"] += 1
            live["max"] = max(live["max"], live["n"])
        time.sleep(0.02)  # hold the "API call" so any un-gated overlap would be observed
        with lock:
            live["n"] -= 1
        return ("Gerenderter Inhalt " * 60, "", False)

    monkeypatch.setattr(sgai, "_render", fake_render)
    sb = _FakeSB(store={"program_source_freshness": []})

    def one(i):
        return sgai.render_and_store(sb, f"p{i}", f"http://x/js{i}", _row(url=f"http://x/js{i}"), NOW)

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(one, range(8)))

    assert 1 <= live["max"] <= w._SGAI_CONCURRENCY  # gate held across all pool threads


def test_render_skips_recent_duplicate(monkeypatch):
    # a race already rendered this source seconds ago -> skip (no paid render, keep status)
    called = []
    monkeypatch.setattr(sgai, "_render", lambda url: called.append(url) or ("x" * 2000, "", False))
    row = {"program_id": "p1", "url": "http://x/js", "status": "changed",
           "sgai_checked_at": "2026-07-06T11:59:30+00:00"}  # 30s before NOW
    sb = _FakeSB(store={"program_source_freshness": [row]})
    st = sgai.render_and_store(sb, "p1", "http://x/js", row, NOW)
    assert st == "obsolete" and called == []  # skipped: no render, stored status kept
