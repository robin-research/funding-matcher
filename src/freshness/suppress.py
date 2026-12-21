"""Curator „harmless" change suppression (see docs/freshness-detection.md).

A curator marks a diff hunk (a recurring-but-irrelevant change — a stock ticker, opening
hours, a news teaser) as harmless. We store a **context-anchored** rule: the stable lines
just before and after the volatile slot, plus a bounded gap. Before hashing a page we drop
each rule's slot, so those recurring changes stop flipping the signature — without touching
anything the curator didn't explicitly mark.

Pure functions, no I/O. Safety by construction:
* a rule needs stable context on BOTH sides (edge-of-page changes can't be marked), and
* the drop can never exceed the marked gap size + slack (`max_gap`), so a mislocated /
  drifted context can shrink what's dropped but never runs away and eats real content.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

_CTX = 2       # context lines kept on each side of the slot
_SLACK = 3     # extra lines allowed beyond the marked gap (page can grow a little)


def _find(lines: List[str], seq: List[str], lo: int, hi: Optional[int] = None) -> int:
    """First index i in [lo, hi] where lines[i:i+len(seq)] == seq, or -1. hi bounds the search
    (inclusive of the start index); None = to the end."""
    if not seq:
        return -1
    last = len(lines) - len(seq)
    if hi is not None:
        last = min(last, hi)
    for i in range(max(0, lo), last + 1):
        if lines[i:i + len(seq)] == seq:
            return i
    return -1


def _drop_set(lines: List[str], rules: Optional[List[Dict[str, Any]]]) -> set:
    """Indices of `lines` dropped by the rules' volatile slots. Bounded per rule by `max_gap`."""
    drop: set = set()
    for rule in rules or []:
        before = rule.get("before") or []
        after = rule.get("after") or []
        max_gap = int(rule.get("max_gap") or 0)
        if not before or not after:
            continue  # unanchored rule → ignore (never happens for accepted rules)
        start = 0
        while True:
            b = _find(lines, before, start)
            if b < 0:
                break
            bend = b + len(before)
            a = _find(lines, after, bend, bend + max_gap)  # after-context within the gap
            if a >= 0:
                drop.update(range(bend, a))
                start = a  # keep scanning past this slot (context may repeat)
            else:
                start = b + 1
    return drop


def apply(lines: List[str], rules: Optional[List[Dict[str, Any]]]) -> List[str]:
    """Drop every rule's volatile slot from `lines`. Bounded: never removes more than a
    rule's `max_gap` lines. Returns a new list; input unchanged."""
    if not rules:
        return list(lines)
    drop = _drop_set(lines, rules)
    if not drop:
        return list(lines)
    return [ln for i, ln in enumerate(lines) if i not in drop]


def apply_with_map(lines: List[str], rules: Optional[List[Dict[str, Any]]]):
    """Like ``apply``, but also returns, for each surviving line, its index in the ORIGINAL
    ``lines``. Lets a caller map a hunk found in the suppressed text back to raw line ranges
    (per-hunk „Übernehmen"): returns ``(suppressed_lines, raw_indices)``."""
    drop = _drop_set(lines, rules) if rules else set()
    kept = [(i, ln) for i, ln in enumerate(lines) if i not in drop]
    return [ln for _, ln in kept], [i for i, _ in kept]


def rule_matches(lines: List[str], rule: Dict[str, Any]) -> bool:
    """True if the rule currently applies to `lines` — its before-context is found with the
    after-context within `max_gap`. Used to tell a curator whether a suppression is still
    active (catches something now) or inert („trifft aktuell nichts", context drifted)."""
    before = rule.get("before") or []
    after = rule.get("after") or []
    max_gap = int(rule.get("max_gap") or 0)
    if not before or not after:
        return False
    start = 0
    while True:
        b = _find(lines, before, start)
        if b < 0:
            return False
        bend = b + len(before)
        if _find(lines, after, bend, bend + max_gap) >= 0:
            return True
        start = b + 1


def rule_slice(lines: List[str], rule: Dict[str, Any]) -> List[str]:
    """The lines this rule currently drops from `lines` (all matched slots concatenated), or
    [] if it matches nothing. Lets the UI show a curator what a rule actually suppresses now,
    instead of an abstract before/after + gap count."""
    before = rule.get("before") or []
    after = rule.get("after") or []
    max_gap = int(rule.get("max_gap") or 0)
    if not before or not after:
        return []
    out: List[str] = []
    start = 0
    while True:
        b = _find(lines, before, start)
        if b < 0:
            break
        bend = b + len(before)
        a = _find(lines, after, bend, bend + max_gap)
        if a >= 0:
            out.extend(lines[bend:a])
            start = a
        else:
            start = b + 1
    return out


def _sample(removed: List[str], added: List[str]) -> str:
    a = removed[0] if removed else ""
    b = added[0] if added else ""
    s = f"{a} → {b}" if a and b else (a or b)
    return s[:160]


def rule_id(before: List[str], after: List[str]) -> str:
    return hashlib.sha256(json.dumps([before, after], ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


def rule_from_hunk(hunk_lines: List[str], ctx: int = _CTX, slack: int = _SLACK) -> Optional[Dict[str, Any]]:
    """Derive a context-anchored rule from a unified-diff hunk's body lines (each prefixed
    ' ' context / '-' removed / '+' added; no @@ header). None if it can't be anchored on
    both sides (edge-of-page change) or has no changes."""
    body = [ln for ln in hunk_lines if ln[:1] in (" ", "-", "+")]
    changed = [i for i, ln in enumerate(body) if ln[:1] in ("-", "+")]
    if not changed:
        return None
    first, last = changed[0], changed[-1]
    before = [ln[1:] for ln in body[:first] if ln[:1] == " "][-ctx:]
    after = [ln[1:] for ln in body[last + 1:] if ln[:1] == " "][:ctx]
    if not before or not after:
        return None  # need stable anchors on both sides
    removed = [ln[1:] for ln in body if ln[:1] == "-"]
    added = [ln[1:] for ln in body if ln[:1] == "+"]
    # max_gap must span the WHOLE slot between the outer anchors — including any *context*
    # lines interspersed among the changes (e.g. a weather widget whose rows reorder around
    # stable labels). Counting only changed lines underestimates the gap, so the after-anchor
    # falls outside it and the rule matches nothing.
    span = body[first:last + 1]
    new_span = sum(1 for ln in span if ln[:1] in (" ", "+"))
    old_span = sum(1 for ln in span if ln[:1] in (" ", "-"))
    return {
        "id": rule_id(before, after),
        "before": before,
        "after": after,
        "max_gap": max(new_span, old_span) + slack,
        "sample": _sample(removed, added),
    }
