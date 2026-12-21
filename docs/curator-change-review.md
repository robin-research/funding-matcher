# Curator change review (per-hunk Ignorieren / Übernehmen + suppression rules)

How a **human** resolves a source change that freshness flagged (`docs/freshness-detection.md`). The
**change-triage agent** (`docs/change-triage-agent.md`) is a robot curator that uses the *same* repo
machinery headlessly — this doc is the human half; the agent doc is the automated half. Design
rationale (why per-hunk, why the optimistic lock, why self-heal) is in `docs/design-decisions.md`.

<p align="center">
  <img src="images/demo-freshness.webp" alt="Demo of the change review: programs needing action, a changed source, and each change shown as a diff with the buttons Ignorieren and Übernehmen.">
  <br>
  <sub><b>Change review</b> — programs needing action, their changed sources, and each change as a diff to
  ignore („Ignorieren") or accept („Übernehmen"). Recorded on the project's demo instance; the user
  interface is in German.</sub>
</p>

## The model: three levers over one source

Per source we store `anchor_content` (approved baseline), `last_content` (latest fetch), a rolling
`history` of hashes, `ignore_rules`, and an `adopted_log` audit trail. A curator has three levers,
all now **per-hunk-capable** and applied as one atomic, optimistically-locked write:

| Lever | What it does | Anchor | Rule |
|---|---|---|---|
| **Ignorieren** | this recurring change is noise → suppress it forever | spliced to clear now (self-heal) | adds a context-anchored rule |
| **Übernehmen** (adopt) | this change is real and I've handled it → accept current | spliced in (re-baseline this hunk) | none; logged to `adopted_log` |
| **leave** | I haven't decided → keep it flagged | untouched | none |

Whole-source **Übernehmen** (`resolve_source`) survives as a shortcut for **PDFs** (byte-only, no
line diff) and an "accept everything" button; the granular path below is the HTML/PDF-text default.

## Per-hunk decisions — one atomic, base-sig-guarded transaction

`repo.apply_source_decisions(program_id, url, base_sig, decisions)` (endpoint
`POST /ingest/programs/{id}/sources/apply`; `decisions = [{index, action: ignore|adopt}]`):

1. Re-read the row; recompute the reviewed diff from stored `anchor_content`/`last_content`/`rules`.
2. **Optimistic lock:** `diff_sig(diff) == base_sig` else raise `SourceDiffConflict` → **HTTP 409**.
   Guards a worker re-fetch (or rule change) mid-review — a stale decision can't silently clobber.
3. Build `new_rules` (existing + a rule per ignored hunk, deduped) and `new_anchor`: **both** adopted
   and ignored hunks are spliced with the current lines, so an `ignore` clears the hunk **now** even
   when its rule is one-sided / un-anchorable (**self-heal**); the rule still guards the recurrence.
   Only true adopts go to `adopted_log` (`by:"user"`); ignores are audited as their rule.
4. Re-baseline + reset the grid in one write; `status` is set **directly** from `a_sig != b_sig`
   (not via `classify()`'s settle window — a still-changed source would otherwise read ok for K
   checks; safe because obsolete programs are excluded from the sweep so `classify` never re-runs).

**Why this is exact:** hunks are `difflib` opcodes — a disjoint, ordered, complete partition — so
hunk identity is a **position** in one deterministic partition (index against the base-sig'd diff),
never a text match. Robust under repeated content, adjacency (two changes with no unchanged line
between them are one inseparable hunk — correct), and coexisting rules. Adopt splicing operates on
**raw** line ranges (`structured_hunks` carries `a:(i1,i2)`, `b:(j1,j2)` via the suppressed→raw index
map), so displayed hunk `i` ≡ server hunk `i`. Splice order is irrelevant (disjoint ranges commute).

**UI:** each hunk has immediate `Ignorieren` / `Übernehmen` buttons (one-item batch with the
source's `diff_sig`; no staged „Anwenden"). On success the diff refetches and the handled hunk
disappears; a 409 shows „Inhalt hat sich geändert — bitte erneut prüfen" and refetches. The agent's
inline „KI-Einschätzung", the „Ignorier-Regeln" list, and the „Übernommene Änderungen" audit log all
render here (`FreshnessDetail`).

## Suppression rules — how an `ignore` is anchored (`src/freshness/suppress.py`)

`rule_from_hunk(hunk)` derives a **context-anchored** rule: the stable lines just before/after the
change (`before`/`after`) plus a bounded `max_gap`. At hash time, `suppress.apply` drops the lines
*between* the anchors from **both** sides, so a recurring change in that slot no longer moves the
signature. Safety: a rule can only ever drop up to `max_gap` lines between two matched anchors — a
mislocated rule shrinks what it drops, it never runs away; an un-anchorable change yields no rule
(and self-heals via adopt instead). `rule_matches` / `rule_slice` tell the UI whether a rule is
currently *active* („trifft aktuell nichts" when its context has drifted).

- `mark_source_harmless` (`POST …/sources/ignore`) — single-hunk shortcut; adds one rule, keeps
  the anchor, recomputes (`_recompute_source`). The per-hunk `apply` path above is the general case.
- `unignore_source` (`DELETE …/sources/ignore/{rule_id}`) — remove a rule, keep the anchor,
  recompute (the region diffs again). If the removed rule was `created_by:"agent"`, its id is
  recorded in `triage_dismissed` so the agent never re-adds it (never fights a curator).
- `resolve_source` (`POST …/sources/resolve`) — whole-source re-anchor (accept current as baseline,
  reset history to one entry, keep rules). For PDFs and "accept everything".

`_recompute_source` (used by mark/delete) keeps the anchor and recomputes verdict decisively from
anchor↔last (not the stale settle window). `_reanchor_source` (used by resolve) moves the anchor.
Re-anchoring happens in exactly three places: **resolve**, a **representation switch** (HTML ⇄ SGAI
markdown ⇄ PDF text/bytes, automatic), and a **baseline reset** (`src.freshness.baseline`). Rules survive all three.

## Shared with the agent
`apply_triage` (headless, no base-sig review) reuses the same splice / self-heal / `adopted_log`
mechanics; an agent `ignore` = rule + self-heal splice, an agent `adopt` = splice + `adopted_log`
(`by:"agent"`). See `docs/change-triage-agent.md`.

## Tests
`tests/unit/ingestion/test_apply_decisions.py` (per-hunk: 4-hunk partial accept, order-independence,
additions/deletions/edges/adjacency, rule-suppressed neighbour, self-heal, `adopted_log`, 409),
`test_clear_rules.py`, and `tests/unit/freshness/test_suppress.py` (`rule_from_hunk` / `rule_matches`
/ `rule_slice`).
