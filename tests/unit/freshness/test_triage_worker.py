"""Outbox triage worker loop (docs/change-triage-agent.md): claim → triage each program →
mark processed; a bad program is marked error (retried) and never wedges the batch. The actual
judging (`triage_program`) is stubbed — that logic is covered by tests/unit/change_triage."""

from __future__ import annotations

from src.freshness import triage_worker as tw
from tests.unit.freshness.test_worker import _FakeSB


def _event(eid, pid):
    return {"id": eid, "aggregate_id": pid}


def _sb(events, programs):
    return _FakeSB(
        store={"funding_programs": programs, "program_triage_outbox": []},
        rpc_data={"claim_program_triage_outbox": events},
    )


def _updates(sb, table):
    return [p for (t, op, p) in sb.ops if t == table and op == "update"]


def test_drain_processes_each_claimed_program(monkeypatch):
    seen = []
    monkeypatch.setattr("src.assistants.change_triage.run.triage_program",
                        lambda prog, today, dry_run=False: seen.append(prog["id"]) or {"ignored": 1})
    sb = _sb([_event("e1", "p1")], [{"id": "p1", "name": "P1", "organization": "O", "description": "d"}])
    res = tw.drain_once(sb, 5)
    assert res == {"claimed": 1, "processed": 1, "errored": 0}
    assert seen == ["p1"]                                   # the program was judged
    assert _updates(sb, "program_triage_outbox")[-1].get("processed_at")  # marked processed


def test_drain_marks_error_without_wedging_the_batch(monkeypatch):
    # first program raises, second succeeds — the batch still finishes and the good one is processed.
    def fake(prog, today, dry_run=False):
        if prog["id"] == "bad":
            raise RuntimeError("boom")
        return {"ignored": 0}
    monkeypatch.setattr("src.assistants.change_triage.run.triage_program", fake)
    progs = [{"id": "bad", "name": "B", "organization": "O", "description": "d"},
             {"id": "ok", "name": "G", "organization": "O", "description": "d"}]
    sb = _FakeSB(store={"funding_programs": progs, "program_triage_outbox": []},
                 rpc_data={"claim_program_triage_outbox": [_event("e1", "bad"), _event("e2", "ok")]})
    # _fetch_program (fake select ignores .eq) returns store[0] for BOTH events → force per-id lookup
    monkeypatch.setattr(tw, "_fetch_program", lambda sb, pid: {"id": pid, "name": pid, "organization": "O", "description": "d"})
    res = tw.drain_once(sb, 5)
    assert res == {"claimed": 2, "processed": 1, "errored": 1}
    upds = _updates(sb, "program_triage_outbox")
    assert any("error" in u and u.get("claimed_at") is None for u in upds)  # bad → unclaimed for retry
    assert any(u.get("processed_at") for u in upds)                          # good → processed


def test_drain_no_events_is_a_noop():
    sb = _FakeSB(store={"funding_programs": []}, rpc_data={"claim_program_triage_outbox": []})
    assert tw.drain_once(sb, 5) == {"claimed": 0, "processed": 0, "errored": 0}
    assert sb.ops == []


def test_process_row_skips_a_deleted_program(monkeypatch):
    monkeypatch.setattr(tw, "_fetch_program", lambda sb, pid: None)
    called = []
    monkeypatch.setattr("src.assistants.change_triage.run.triage_program",
                        lambda *a, **k: called.append(1))
    tw.process_row(_FakeSB(), _event("e1", "gone"))
    assert called == []                                     # nothing to triage, no crash
