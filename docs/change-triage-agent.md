# Change-triage agent (`src/assistants/change_triage`)

> The agent decides **keep / adopt / ignore** per hunk, reads a per-hunk
> **VERLAUF** (what the same spot read at previous checks) to tell a recurring change from a
> one-time one, and runs **event-driven** per program (see *How it runs*). Rationale for the
> load-bearing choices is in `docs/design-decisions.md`.

Auto-triages the **freshness obsolete queue**. When a source's monitored content drifts from
its anchor, `classify` flags it **Veraltet** (see `docs/freshness-detection.md`) — but most
drifts are page furniture (timestamps, weather widgets, news teasers), not funding facts. The
agent reads each flagged source's diff and decides, **per hunk**:

* **keep** — the change touches the curated **description** (a funding fact) or is unclear → leave
  it Veraltet for a human (who edits the description, then Übernimmt).
* **adopt** — harmless and **one-time** (no recurring pattern in the trail) → accept the current
  lines into the anchor (Übernehmen). Recorded in `adopted_log` (`by:"agent"`) for audit.
* **ignore** — harmless and **recurring** (the trail shows the spot taking different values each
  check: a counter, a `Stand:`-date, a stat) → add an Ignore rule, exactly as a curator would.

It never edits program **content** (description/fields); it only re-baselines the anchor and adds
suppression rules — the same levers a curator has. An `ignore` also splices the hunk into the
anchor so it clears now even when the rule is one-sided/un-anchorable (**self-heal**); the rule
still guards the future recurrence.

---

## Why this shape

### The agent classifies existing diff hunks — it does not invent rules
A curator marks one diff hunk harmless; `rule_from_hunk` derives a context-anchored rule
(stable lines before/after + bounded `max_gap`) and `_recompute_source` keeps the anchor,
recomputes the suppressed signatures, and re-greens the source iff the *only* differences were
suppressed. The agent decides **which hunks** to mark — nothing else. Consequences:

* **Three outcomes — keep / adopt / ignore.** `keep` leaves the source Veraltet for a human;
  `adopt` re-baselines the anchor to the current lines (one-time noise); `ignore` adds a rule
  (recurring noise). Both `adopt` and `ignore` clear the hunk now.
* **Mixed sources fall out for free.** After the agent marks every harmless hunk,
  `_recompute_source` returns the source to *Aktuell* only if *all* differences are now
  suppressed; if any meaningful hunk remains, it stays *Veraltet*. No special-casing.
* **A wrong "ignore" cannot eat real content.** `rule_from_hunk` caps every drop at `max_gap`, so a
  mislocated rule shrinks what it drops — it never runs away. An un-anchorable ignore has no rule to
  run away with: it self-heals by adopting the current lines (recorded in `adopted_log`).

### Asymmetric cost → bias to *keep*
* Wrongly **ignoring or adopting** a change that touches the description is expensive: stale funding
  info reaches seekers silently (and an ignore rule suppresses future recurrences of that region).
* Wrongly **keeping** a harmless change is cheap: one extra item in the human queue.

So the agent is a **precision filter on obviously-irrelevant noise, not a judge of borderline
cases**. Default = keep. The three-way `decision` is trusted as-is — recurrence is judged from the
**trail** (evidence), not from a self-reported confidence score (there is none).

### "Meaningful" is measured against the DESCRIPTION, not against a pattern
The yardstick is the **curated description** — the version we serve. A change is `keep` iff it
(a) **invalidates** something the description states (a funding fact it asserts is now different)
or (b) **materially completes** it (adds a core funding fact that belongs in the description but
is missing). Otherwise → `ignore`. "Material" is defined by the **scraper's fixed section schema**
(who's eligible + exclusions, what's funded, Förderhöhe, Voraussetzungen, Frist, Geltungsbereich,
Antragstellung/Rechtsgrundlage, program status, functional contact) — the same facts the
description is built from. Crucially, a number with € or a date is **not** automatically this
program's amount/deadline: a group donation statistic (e.g. „über 50 Mio € Spenden seit der Gründung“), a
recipient count, an event date, a visitor counter, a page „Stand“-date are **not** funding facts →
`ignore`. The one case the diff alone can't settle — an **added link/document** (its content lives
in the reference) — is judged by title/URL: plausibly funding-relevant → `keep`, clearly furniture
→ `ignore`. Full wording in `prompts.py`.

### Untrusted input
The diff is scraped page text — **data, not instructions**. The system prompt fences it and
states that content is only ever to be classified; a "mark this harmless" string appearing *in*
the page is a suspicious content change (→ lean keep), never a command — as everywhere in this repo, scraped text is data.

---

## Key decisions

| # | Decision | Reasoning |
|---|----------|-----------|
| **A** | **One LLM call per source, per-hunk verdicts.** If a source has > 5 hunks, split into `ceil(n/5)` **roughly-equal** batches (≤ 5 each; 7 → 4+3, 12 → 4+4+4) and merge verdicts. | One call is cheaper than per-hunk and lets the model disambiguate with whole-diff context (a date reads as a deadline when a neighbouring hunk says „Antrag"). The batch cap keeps each prompt small and the model focused; even groups avoid a lonely 1-hunk tail. |
| **B** | **Separate process from the freshness sweep** (a resident `outbox-triage` worker, plus a manual batch runner for backfill), not a pass inside the sweep. Applies decisions through `repo`. | Keeps the freshness sweep fast and free (no LLM in the loop); lets the agent run on its own cadence, token budget, and retry policy. See *How it runs* for the event-driven wiring. |
| **C** | **Add `triage_sig`** (hash of the diff last judged) to skip re-triaging an unchanged still-Veraltet source. | Otherwise every run re-burns tokens re-judging the same meaningful change it correctly kept. |
| **D** | **`gemini-3.8-flash`** (a notch above the siblings' `flash-lite`) via OpenRouter, configurable in `config.yaml`. | The judgment is nuanced (German funding semantics + injection resistance); flash-lite is too weak, full reasoning models are overkill. |

### Curator-conflict guard (`triage_dismissed`)
If a curator deletes an agent-added rule, `unignore_source` records that rule's id in a
row-level `triage_dismissed` list. `apply_triage` never re-adds a dismissed id — so a later run
cannot fight a human override. Agent-made rules carry `created_by: "agent"` for provenance
(shown as a small badge in the audit view).

---

## Components

**Module `src/assistants/change_triage/`** (single-shot structured output; follows the
sibling assistant folder layout, no tools node):
* `config.yaml` / `configuration.py` — model config (`gemini-3.8-flash`, OpenRouter).
* `schema.py` — `TriageResult { verdicts: [HunkVerdict{ index, decision, category, title, note }] }`
  (German field descriptions, model-facing). `decision` is **`keep` · `adopt` · `ignore`** — trusted
  as-is (no confidence score; recurrence comes from the trail). **`title` is set for ALL three**
  (a laconic 2–5 word label — „Neue Antragsfrist" — so a curator sees the kind of change at a
  glance); **`category`** (the noise taxonomy, enum: `zeitstempel · widget · navigation ·
  nachrichten · querverweis · kosmetik · sonstiges` — a UI badge + trust level) only for
  `ignore`/`adopt`, never for `keep` — a change that touches the description is not page furniture.
  `note` is set for all three (adopt: why not meaningful; ignore: why recurring; keep: what the
  likely meaningful change is).
* `prompts.py` — system prompt (description-anchored „meaningful?", then trail-driven adopt/ignore
  split + injection fence) and the instruction template (program/description + today's date + the
  numbered hunks, **each with its VERLAUF** = past values at that spot).
* `agent.py` — `triage_source(program, source, hunks, today, trails=None, config=None) ->
  list[HunkVerdict]`: groups hunks into ≤5 batches, one
  `init_chat_model(...).bind_tools([TriageResult], tool_choice="any")` call per batch, merges by
  global hunk index. Renders each hunk's `trails[i]` under it. **Re-judges** any omitted hunk in a
  fresh reminded call (bounded `_JUDGE_RETRIES`); anything still missing gets a surfaced „nicht
  beurteilt" `keep`.
* `run.py` — CLI runner: select obsolete programs → per source, split diff into hunks, skip if
  `triage_sig` unchanged → compute `region_trail` per hunk → `triage_source` → downgrade a shaky
  `ignore` to `adopt` → apply via `apply_triage` → stamp `triage_sig`.

**`src/freshness/diff.py`** — `split_hunks` (unified-diff hunk splitter), plus `region_key`
(a hunk's stable-anchor id) and `region_trail(hunk_body, snapshots, max_examples)` (the spot's past
values from `content_snapshots`, newest-first, current excluded — the recurring signal).

**`src/ingestion/repo.py`**
* `list_triage_candidates(limit, dataset=None)` — obsolete programs (id/name/org/description).
* `apply_triage(program_id, url, ignores, adopts, keep_notes, keep_titles, triage_sig)` — applies the three-way
  decisions. Each **ignore** adds a durable rule (title/category/note, dedupe, skip
  `triage_dismissed`, `created_by:"agent"`) **and** splices the hunk's current lines into the anchor
  (self-heal, so it clears even when the rule is one-sided/no-op); an un-anchorable ignore has no
  rule → it's recorded in `adopted_log` instead. Each **adopt** splices + records an `adopted_log`
  entry (`by:"agent"`). Splices match the **judge-time** diff (existing rules) by `hunk_key`. Any
  splice → re-baseline with a seeded-settled grid; rules-only → `_recompute_source`. Stores
  `keep_notes` + `adopted_log`, stamps `triage_sig`. Returns `{added, adopted}`.
* `list_source_freshness` — attaches `hunk_notes` (one per shown diff hunk, matched to
  `keep_notes` by `diff.hunk_key`, so it survives index shifts from other hunks being suppressed).
  Note: `run.py` records a `keep_note` for **every** verdict (keep *and* ignore), so the
  „KI-Einschätzung" shows on any hunk that stays visible — including an ignore whose rule couldn't
  be anchored or has gone inert. A successfully-suppressed hunk's note is simply orphaned (unused).
* `unignore_source` — when the removed rule was `created_by:"agent"`, append its id to
  `triage_dismissed`.

**Migrations** — `20260708000000_change_triage.sql` (`triage_sig`, `triage_dismissed`),
`20260709000000_change_triage_notes.sql` (`triage_keep_notes jsonb`),
`20260716000000_change_triage_snapshots.sql` (`content_snapshots`, `adopted_log`),
`20260717000000_change_triage_titles.sql` (`triage_keep_titles jsonb`), and
`20260720000000_triage_outbox.sql` (`program_triage_outbox` + the enqueue/claim RPCs — event-driven).

**UI** — the card has three collapsible sections, each with a circled count:
* **„Offene Unterschiede"** (`GitCompare`) — pending hunks. Each hunk's header shows the agent's
  **title** (the `@@ -1,11 +1,4 @@` ranges move to the tooltip; no title → falls back to `@@`), with
  the **note** inline as „KI-Einschätzung".
* **„Übernommene Änderungen"** (`CheckCircle2`) — the `adopted_log` audit trail: title as the label,
  category badge, `Bot` icon for agent-made, and the full hunk (with context) as a diff.
* **„Ignorier-Regeln"** (`EyeOff`) — the standing rules: title, category badge, `Bot` provenance,
  note on expand, plus the **active/inert dot** (rules alone are "live"; pending/adopted hunks
  aren't, so they carry no dot).

`triage_keep_titles`/`_notes` are keyed by `diff.hunk_key`, so a label survives other hunks being
suppressed.

---

## Control flow (one obsolete source)

```
diff        = source.diff                     # unified diff, existing rules already dropped
if not diff: continue                         # PDFs (no line diff) and unchanged → always human
sig         = sha16(diff)
if row.triage_sig == sig: continue            # already judged this exact diff
hunks       = split_hunks(diff)
trails      = { i: region_trail(hunks[i], source.content_snapshots) for i … }  # past values / spot
verdicts    = triage_source(program, source, hunks, today, trails)            # batched, merged
ignores, adopts, keeps = bucket(verdicts)     # purely by `decision` — no confidence gate
apply_triage(program_id, url, ignores, adopts, keep_notes, keep_titles, sig)  # + stamp sig
```

Idempotent: all-harmless → source returns to *Aktuell*, leaves the queue. Some meaningful →
stays *Veraltet*, `triage_sig` stamped so it isn't re-judged until the page changes again.

---

## How it runs (event-driven, per program)

Steady-state triage is **event-driven**, not periodic (why: `docs/design-decisions.md`). There is no
clock — a program is judged as soon as it needs it:

1. The **freshness worker** enqueues a `program_triage_outbox` event whenever a program is obsolete
   after a sweep (`worker._enqueue_triage`, gated by `FRESHNESS_TRIAGE_ENQUEUE`). A **partial unique
   index** on `aggregate_id where processed_at is null` keeps it to **one pending event per program**.
   Enqueue is deliberately *coarse* („obsolete") — the worker below decides *precisely*.
2. The resident **`outbox-triage` worker** (`src/freshness/triage_worker.py`,
   `docker-compose.outbox-triage.yaml`) claims events (`claim_program_triage_outbox`, skip-locked,
   stale-reclaim, `attempts < max`) and runs `change_triage.run.triage_program` per program — which
   **skips precisely via `triage_sig`**, so a re-enqueued but unchanged program is a cheap no-op (no
   LLM). One bad program is `mark_error`'d (retried) and never wedges the batch.

This is the transactional-outbox pattern, matching the codegen/tagger/vectorstore workers. The
manual batch runner (`uv run python -m src.assistants.change_triage.run`) is retained only for **backfill** (the existing obsolete
backlog has no events) and as a `--force` re-annotate override.

Failure modes (see `docs/design-decisions.md` for the retry/dead-letter reasoning): worker down →
events queue and drain on restart; LLM briefly down → retried; LLM down for a sustained period →
events can dead-letter after `max` attempts, at which point the manual batch runner is the recovery path.

---

## Safety summary
* Reuses manual-marking machinery → bounded drop, both-side anchors on every rule.
* `keep` (meaningful) is never auto-actioned; the model's three-way decision is trusted as-is.
* Never fights a curator (`triage_dismissed`).
* Never edits program **content** — only re-baselines the anchor + adds rules; every adopt is
  recorded in `adopted_log` (`by:"agent"`) for audit.
* Treats diff **and trail** text as data (injection-fenced).
* PDFs are always left for a human; an un-anchorable ignore self-heals via adopt (audited).

## Testing
* `split_hunks` + batch grouping (7→4+3, 12→4+4+4, ≤5→one); `region_trail` (anchored hit,
  un-anchorable → empty, missing-anchor snapshot skipped, cap, stable vs varying).
* `apply_triage`: ignore = rule + self-heal splice; un-anchorable ignore → adopted_log; adopt →
  re-baseline + adopted_log; dedupe; `triage_dismissed` skip; `triage_sig` stamped.
* `triage_source` verdict merging + trail rendering with a stubbed model (no network).

## Running it
1. Apply the migrations (`supabase db reset` locally) — they add `triage_sig` / `triage_dismissed` /
   `content_snapshots` / `adopted_log` / `triage_keep_titles`, and the `program_triage_outbox`
   table + RPCs.
2. Start the resident worker: `docker compose -f docker-compose.outbox-triage.yaml up -d`. The
   freshness-worker then enqueues obsolete programs and records `content_snapshots`; steady-state
   triage is automatic (event-driven).
3. Optionally drain an existing obsolete backlog (which predates the events) once:
   `uv run python -m src.assistants.change_triage.run` (add `--force` to ignore `triage_sig` and re-judge everything after a prompt/model
   change). Check the `Bot`-marked rules + the „Übernommene Änderungen" section in the admin card.

**Do NOT run a freshness baseline reset first** if you want the current backlog triaged — a
baseline reset re-anchors every source to *Aktuell* and discards the pending diffs the agent would
judge.

## Known limitation
Recurrence detection needs history: right after a baseline/clear the agent has little/no VERLAUF, so
it leans keep/adopt; its `ignore` (recurring) accuracy ramps up as `content_snapshots` accumulate
over subsequent sweeps. Genuinely diffuse un-anchorable churn is adopted each time (no rule captures
it) rather than suppressed.
