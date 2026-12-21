"""Interpret a source change for the curator (see docs/freshness-detection.md).

Pure functions over the stored anchor + last-successful content. Two kinds of source:

* HTML — content is line-normalized visible text; we show a **git-style unified diff**
  (difflib) and make NO judgement about whether it's meaningful (dates vs funding terms
  is too ambiguous — the curator reads the diff).
* PDF — content is the **extracted text** when we can read it (then it diffs exactly like HTML,
  see docs/freshness-detection.md), otherwise a byte snapshot ``len=<bytes>;sha=<hash>`` for
  what we can't read (scans/encrypted/corrupt) — there we can only say *that* the file changed.

No LLMs. ``interpret`` returns ``{verdict, summary, diff}`` where verdict ∈
{unchanged, changed, cosmetic, substantive} and ``diff`` is the unified-diff lines.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import re
from typing import Any, Dict, List, Optional

from src.freshness.suppress import apply_with_map as _suppress_map

# A change is "major" (→ human gate, not auto-triage) when most of the KNOWN-GOOD content DISAPPEARED
# — a redesign / hijack fingerprint. Keyed on the DELETION ratio, so a large ADDITION (a news section)
# never trips it. Threshold is deliberately HIGH; the absolute floor stops a tiny page tripping on noise.
_MAJOR_DELETION_RATIO = float(os.environ.get("FRESHNESS_MAJOR_DELETION_RATIO", "0.8"))
_MAJOR_MIN_LINES = int(os.environ.get("FRESHNESS_MAJOR_MIN_LINES", "10"))


def structured_hunks(
    anchor_content: Optional[str], last_content: Optional[str], rules: Optional[List[Dict[str, Any]]] = None
) -> List[Dict[str, Any]]:
    """The HTML diff as a list of hunks, each carrying its RAW line ranges so a caller can adopt
    just that hunk into the anchor (per-hunk „Übernehmen"). Curator „harmless" slots (`rules`) are
    dropped from both sides first (same view the curator diffs), but the ranges are into the
    ORIGINAL (raw) content. Each hunk: ``{header, body, a:(i1,i2), b:(j1,j2)}`` where ``body`` is
    the unified-diff body (' '/'-'/'+') and ``a``/``b`` are raw ranges into anchor/last lines.
    `interpret`'s flat ``diff`` is built from this, so the shown hunks and these are 1:1 in order."""
    a_raw = (anchor_content or "").splitlines()
    b_raw = (last_content or "").splitlines()
    sup_a, map_a = _suppress_map(a_raw, rules)
    sup_b, map_b = _suppress_map(b_raw, rules)
    if sup_a == sup_b:
        return []
    map_a2 = map_a + [len(a_raw)]  # sentinel: exclusive end past the last surviving line
    map_b2 = map_b + [len(b_raw)]
    sm = difflib.SequenceMatcher(None, sup_a, sup_b, autojunk=False)
    hunks: List[Dict[str, Any]] = []
    for group in sm.get_grouped_opcodes(2):
        sa1, sa2 = group[0][1], group[-1][2]
        sb1, sb2 = group[0][3], group[-1][4]
        body: List[str] = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                body += [" " + ln for ln in sup_a[i1:i2]]
            else:
                body += ["-" + ln for ln in sup_a[i1:i2]]
                body += ["+" + ln for ln in sup_b[j1:j2]]
        hunks.append({
            "header": f"@@ -{sa1 + 1},{sa2 - sa1} +{sb1 + 1},{sb2 - sb1} @@",
            "body": body,
            "a": (map_a2[sa1], map_a2[sa2]),
            "b": (map_b2[sb1], map_b2[sb2]),
        })
    return hunks


def unified_from_hunks(hunks: List[Dict[str, Any]]) -> List[str]:
    """Flatten structured hunks into a git-style unified diff (what the UI renders + splits)."""
    if not hunks:
        return []
    out = ["--- Anker", "+++ Aktuell"]
    for h in hunks:
        out.append(h["header"])
        out.extend(h["body"])
    return out


def diff_sig(diff_lines: List[str]) -> str:
    """Stable signature of a shown diff — the optimistic-concurrency base for a batch of per-hunk
    decisions. If the source is re-fetched (or rules change) mid-review, this changes → 409."""
    return hashlib.sha256("\n".join(diff_lines).encode("utf-8")).hexdigest()[:16]


def hunk_key(hunk_body: List[str]) -> str:
    """Content key for one hunk body — a hash of just its changed (`-`/`+`) lines, ignoring
    context and position. Lets the change-triage agent's per-hunk „keep“ note be re-attached to
    the same hunk on a later view even after other hunks were suppressed (which shifts indices);
    if the hunk's own content changes, the key changes and the stale note drops away."""
    changed = "\n".join(ln for ln in hunk_body if ln[:1] in ("-", "+"))
    return hashlib.sha256(changed.encode("utf-8")).hexdigest()[:16]


def split_hunks(diff_lines: List[str]) -> List[List[str]]:
    """Split a unified diff (as returned by ``interpret``) into per-hunk bodies. Each returned
    body is the run of ``' '``/``'-'``/``'+'`` lines of one ``@@`` hunk (the shape
    ``suppress.rule_from_hunk`` expects) — the ``---``/``+++``/``@@`` header lines are dropped.
    Empty in → empty out. Lets the change-triage agent judge, and anchor a rule on, one hunk."""
    hunks: List[List[str]] = []
    current: Optional[List[str]] = None
    for ln in diff_lines or []:
        if ln.startswith("@@"):
            current = []
            hunks.append(current)
            continue
        if ln.startswith("---") or ln.startswith("+++"):
            continue  # file headers — not part of any hunk body
        if current is not None and ln[:1] in (" ", "-", "+"):
            current.append(ln)
    return [h for h in hunks if h]


def region_key(hunk_body: List[str]) -> Optional[str]:
    """Stable identity of a hunk's SPOT — the rule id of its before/after anchors (content-
    independent, so it survives the volatile value changing every check). None if the hunk can't be
    anchored on both sides. Used to key the adopt audit log and to match a hunk to its past values."""
    from src.freshness.suppress import rule_from_hunk

    r = rule_from_hunk(hunk_body)
    return r["id"] if r else None


def region_trail(
    hunk_body: List[str], snapshots: Optional[List[Dict[str, Any]]], max_examples: int = 3
) -> List[Dict[str, Any]]:
    """What this hunk's SPOT read at previous checks — the change-triage agent's recurring signal.

    Anchors the hunk (``rule_from_hunk``) and slices the same region out of each stored content
    snapshot (bounded, exactly as the rule would). Returns up to ``max_examples`` past values,
    newest first, as ``[{at, lines}]``. The CURRENT value (the hunk's ``+`` side) is skipped — it is
    already visible in the hunk. Empty if the hunk is un-anchorable (no reliable spot to follow)."""
    from src.freshness.suppress import rule_from_hunk, rule_slice

    rule = rule_from_hunk(hunk_body)
    if rule is None:
        return []
    current = [ln[1:] for ln in hunk_body if ln[:1] == "+"]  # the value shown in the hunk already
    out: List[Dict[str, Any]] = []
    for snap in reversed(snapshots or []):                   # stored newest-last → iterate newest-first
        sl = rule_slice((snap.get("content") or "").split("\n"), rule)
        if not sl or sl == current:
            continue
        out.append({"at": snap.get("at"), "lines": sl})
        if len(out) >= max_examples:
            break
    return out


def pdf_snapshot(content_length: Optional[int], content_hash: Optional[str] = None) -> str:
    """Stable string the PDF fingerprint stores as its 'content'. Content-based only — the byte
    ``sha=`` is the change signal (Last-Modified is deliberately NOT included: it flaps on
    re-serves and produced spurious „geändert"). ``len=`` rides along for the size display."""
    base = f"len={content_length if content_length is not None else ''}"
    return f"{base};sha={content_hash}" if content_hash else base


# The `len=…` shape is what identifies a snapshot; the hash charset is deliberately loose (any
# alphanumeric digest), since being strict there only risks misreading a snapshot as document text.
_PDF_SNAP_RE = re.compile(r"^len=\d*(;sha=[0-9A-Za-z]*)?$")


def is_pdf_snapshot(s: Optional[str]) -> bool:
    """True if `s` is a byte-hash PDF snapshot (``len=…;sha=…``) rather than extracted PDF text.
    The two representations describe the same file in incompatible ways, so they must never be
    diffed against each other — a source that flips between them is re-baselined instead."""
    return bool(_PDF_SNAP_RE.match((s or "").strip()))


def _parse_pdf_snapshot(s: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in (s or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _kb(n: int) -> str:
    return f"{n / 1024:.0f} KB"


def interpret(
    source_type: str,
    anchor_content: Optional[str],
    last_content: Optional[str],
    rules: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Describe the change from anchor → last for one source. Curator „harmless" slots (`rules`)
    are dropped from BOTH sides first, so a harmless-only change reads 'unchanged' and never
    appears in the shown diff.

    A PDF whose text we could extract is line-diffed exactly like HTML (same hunks, rules and
    triage); one we could not read (scan/encrypted/corrupt) is a byte snapshot, where we can only
    report THAT it changed."""
    if not anchor_content or last_content is None:
        return {"verdict": "unchanged", "summary": "", "diff": []}

    if source_type == "pdf":
        if anchor_content == last_content:
            return {"verdict": "unchanged", "summary": "", "diff": []}
        a_snap, b_snap = is_pdf_snapshot(anchor_content), is_pdf_snapshot(last_content)
        if a_snap != b_snap:
            # Representation flipped (text ⇄ byte snapshot, e.g. a text PDF replaced by a scan).
            # The two are incomparable; the worker re-baselines the source on its next check, so
            # report no change rather than a garbage diff.
            return {"verdict": "unchanged", "summary": "", "diff": []}
        if a_snap:
            return _interpret_pdf_bytes(anchor_content, last_content)
        # else: both sides are extracted TEXT → fall through to the shared line-diff below.

    # Line diff (HTML + text-extracted PDFs): drop harmless slots, then a raw git-style diff (no
    # judgement). Built from the raw-range-annotated hunks so the shown diff and the adopt ranges
    # can never diverge.
    hunks = structured_hunks(anchor_content, last_content, rules)
    if not hunks:
        return {"verdict": "unchanged", "summary": "", "diff": []}
    return {"verdict": "changed", "summary": "Inhalt geändert", "diff": unified_from_hunks(hunks),
            "major": _is_major_change(anchor_content, hunks)}


def _is_major_change(anchor_content: Optional[str], hunks: List[Dict[str, Any]]) -> bool:
    """True when a content change is 'major' — most of the anchor's lines were DELETED (removed /
    old-lines ≥ threshold, with an absolute floor). Pure addition deletes nothing → never major."""
    removed = sum(1 for h in hunks for ln in h.get("body", []) if ln[:1] == "-")
    old_lines = len((anchor_content or "").splitlines())
    return removed >= _MAJOR_MIN_LINES and old_lines > 0 and removed / old_lines >= _MAJOR_DELETION_RATIO


def _interpret_pdf_bytes(anchor_content: str, last_content: str) -> Dict[str, Any]:
    """Byte-snapshot PDFs (scans/encrypted/corrupt — nothing readable to diff): the hash moving is
    a real content change, but we can only report THAT it changed, not what."""
    a, b = _parse_pdf_snapshot(anchor_content), _parse_pdf_snapshot(last_content)
    alen, blen = a.get("len"), b.get("len")
    if alen and blen and alen != blen:
        try:
            return {"verdict": "substantive", "diff": [],
                    "summary": f"Datei geändert ({_kb(int(alen))} → {_kb(int(blen))})"}
        except ValueError:
            pass
    # same/unknown size but the byte hash moved → a real content edit
    return {"verdict": "substantive", "summary": "Datei geändert", "diff": []}
