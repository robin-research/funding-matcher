# Design decisions (why the system is built this way)

A durable log of the **load-bearing choices** and their reasoning — the "why" that WHAT-docs lose as
they get updated. Each entry: the decision, why, what was rejected, and the consequence. If you fork the
project and change one of these, update the entry so the reasoning stays traceable.

Subsystem references: freshness (`freshness-detection.md`), curator review
(`curator-change-review.md`), triage (`change-triage-agent.md`), ingestion (`ingestion.md`),
operations (`operations.md`), eligibility representation for search — current approach + evaluated
future options (`eligibility-representation.md`).

---

## Freshness detection

### F1 — History + classification, not per-check hashing or content-slicing
**Why.** Hashing the whole normalized page and flagging on the first diff flags a large share of
programs within a day, because pages carry volatile chrome (dates, teasers, counters). A single check cannot
distinguish a real change from noise; the *pattern over time* can.
**Rejected.** Content-slicing (strip "volatile" regions before hashing) — it drops real signal along
with noise. **Consequence.** We keep the full-content signature and add a rolling history +
`classify()`; a change must **settle** (last `K` checks differ from the anchor) before it counts.

### F2 — Program status is the worst-of its sources' statuses (a single badge)
**Why.** Freshness is per-source, but the list/filters need one program-level answer. **Obsolete is
the *worst-of*** (`_STATUS_PRIORITY`), so an obsolete source is *never* hidden — the Veraltet
worklist and the triage enqueue are always complete. **Rejected.** Independent per-state flags (a
program under every applicable filter at once) — more columns/complexity for a self-healing edge.
**Consequence.** A *lower*-priority problem (a dead link on a program that's also obsolete) is
*temporarily* masked and resurfaces when the obsolete clears. Accepted as a known limitation.

### F3 — The anchor is permanent; only re-curation resets it
**Why.** The real question is "has the source diverged from what our stored description is based on?"
— so we compare to the baseline *as of last curation*, not to yesterday. **Consequence.** Drift
never overwrites the anchor; it's reset only by edit / promote-as-update / re-scrape / baseline.

---

## Curator change review & suppression rules

### C1 — Context-anchored ignore rules with a bounded `max_gap`
**Why.** Safety by construction: a rule drops only the lines between two matched stable anchors, and
never more than `max_gap + slack`. A drifted/mislocated context *shrinks* what it drops — it can
never run away and eat real content. **Consequence.** A change with no stable context on both sides
is un-anchorable (no rule) — handled by self-heal (C3). Rules fundamentally cannot suppress "+1 item
in a repeating list" (the anchors aren't unique), which is *why* the adopt-fallback exists.

### C2 — Per-hunk decisions are immediate + optimistically locked, not a staged batch
**Why.** Hunks are a disjoint `difflib` partition, so decisions are independent — there's nothing to
review-then-commit. Each click is a one-item, `base_sig`-guarded transaction; a worker re-fetch
mid-review makes the sig differ → **409**, never a lost update. **Rejected.** A staged „Anwenden"
step. **Consequence.** Fewer clicks, reads like a triage queue (act → the hunk vanishes on refetch).

### C3 — "Ignore" self-heals (rule **+** splice), it doesn't only make a rule
**Why.** A context rule can be one-sided (it suppresses the recurring value on the live side but a
stale block survives on the anchor side) or un-anchorable — so "make a rule" sometimes left the hunk
un-cleared and the button looked dead. **Consequence.** An `ignore` also splices the current lines
into the anchor so the hunk clears *now*; the rule still guards future recurrences. An un-anchorable
ignore has no rule → it's recorded in `adopted_log` so it isn't silent.

---

## Change-triage agent

### T1 — Asymmetric cost → bias to keep
**Why.** Wrongly hiding a change that touches the description is expensive (stale funding info reaches
seekers silently, and an ignore rule suppresses future changes there); wrongly keeping a harmless
change is cheap (one extra item in the human queue). **Consequence.** The agent is a precision filter
on obviously-irrelevant noise, not a judge of borderline cases. Default = keep.

### T2 — "Meaningful" is measured against the DESCRIPTION, not against a number/date pattern
**Why.** Otherwise any € figure tends to be flagged. The yardstick is the curated description: a change is
`keep` iff it *invalidates* a stated fact or *materially completes* one (using the scraper's fixed
section schema for "material"). A group donation stat or an event date is not this program's
Förderhöhe/Frist. **Consequence.** Far fewer false keeps on marketing/stat numbers.

### T3 — Recurrence is DETECTED from a trail, not PREDICTED by the model
**Why.** "Is this recurring?" can't be told reliably from one diff. We give the agent a per-hunk
**VERLAUF** (what that same spot read at previous checks, from `content_snapshots`, matched by
anchor). A value that changes each check is recurring → `ignore`; stable/absent → one-time → `adopt`.
**Rejected.** A confidence-gate on the model's self-assessment — redundant once the trail exists, and
it inflated adopts. There is **no `confidence` field**; the three-way `decision` is trusted as-is.

### T4 — The agent may `adopt` (re-baseline), not only `ignore`
**Why.** The gate that matters is *meaningful vs not*, which is identical for adopt and ignore; the
action (rule vs re-baseline) is secondary, chosen by *recurring vs one-time*. **Consequence.** The
agent can move the anchor — which is more silent than a rule — so every agent adopt is recorded in
`adopted_log` (`by:"agent"`) for audit. It still never edits program *content* and never fights a
curator (`triage_dismissed`). Scraped diff/trail text is treated as data (injection-fenced).

---

## Event-driven triage

### E1 — Transactional outbox, not a scheduler or broker
**Why.** The event (a program went obsolete) is written in the same Postgres as the data → no
lost/phantom jobs, no Redis/Temporal to run, restart-safe, and it matches the three existing outbox
workers. **Consequence.** No native backoff/priority/DLQ — fine for one idempotent event type; a
dedicated framework (pg-boss/river/Temporal) is the path if those needs grow.

### E2 — Enqueue coarsely ("obsolete"), skip precisely (`triage_sig`)
**Why.** Obsolescence is edge-triggered but a program's diff keeps changing *while* it stays obsolete;
enqueuing only on the false→true edge would miss later changes. So the freshness worker enqueues on
*any* obsolete sweep (deduped to one pending event per program), and the worker skips via `triage_sig`
if nothing changed — a cheap no-op, no LLM.

### E3 — A separate worker, not a pass inside the freshness sweep
**Why.** Triage makes rate-limited LLM calls; the sweep is deliberately fast and free. Keeping them
separate stops LLM latency/cost from throttling detection and gives triage its own retry policy.
**Known limitation.** `mark_error` unclaims for immediate retry, so a *sustained* LLM
outage can exhaust attempts and dead-letter a batch. Nothing is lost (the program stays obsolete and
the manual batch runner `uv run python -m src.assistants.change_triage.run` — which bypasses the outbox — is the recovery path). Pacing retries via the stale-reclaim window
would harden this (see FUTURE_WORK.md).

---

## PDF freshness

### P1 — Extracted TEXT is the freshness signature (readable PDFs diff like HTML)
**Why.** Byte-hashing gave an opaque „Datei geändert" with no diff, no rule, no triage — and a
cosmetic re-export (new `/ModDate`, identical content) was a false positive. Extracting text unlocks
the *entire* pipeline for PDFs (hunks, rules, triage). **Consequence.** Unreadable PDFs (scan /
encrypted / corrupt) fall back to a byte snapshot (`method=pdf_bytes`) and say so.

### P2 — Deterministic extraction only; `pypdf` pinned EXACTLY
**Why.** The extracted text *is* the hash input, so a non-deterministic extractor (LlamaParse & co.)
would re-flag every PDF on every sweep — disqualified. For the same reason `pypdf` is pinned to an
exact version: a bump that shifts extraction output would re-flag every PDF at once. **Consequence.**
Treat a pypdf upgrade as a deliberate "re-baseline all PDFs" event, not a routine bump.

### P3 — The byte sha is informational, never part of the signature
**Why.** Folding it in would resurrect the cosmetic-re-export false positive. **Consequence.** A
re-issue with identical text sets `pdf_reissued_at` (shown, not queued). A change confined to an
embedded image (bytes move, text doesn't) is deliberately **not** flagged — in a Förderrichtlinie the
funding facts live in the text, so flagging image changes would manufacture new false positives.

### P4 — Scan detection is structural (no `/Font`), not a char-count guess
**Why.** Extractable text *requires* an embedded font; a char threshold can't tell a cover page from
a scan. The char threshold is the last net (broken CID encodings), not the primary test.

---

## Concurrency

### X1 — Per-host throttle + bounded pool + a separate SGAI gate
**Why.** Different funder domains can be fetched in parallel, but two requests to the *same* host must
be spaced (politeness / anti-block). SGAI is an account-level rate-limited API, so it gets its **own**
concurrency gate independent of the fetch pool.

---

## Ingestion

### I1 — Code/tags are generated at REVIEW time; promotion copies + stamps-to-skip
**Why.** What the curator reviewed and approved is final — re-running expensive codegen/tagging on
promotion would (a) waste work and (b) risk producing *different* output than what was reviewed.
**Consequence.** `promote()` copies `generated_code`/`tags`/`themes` and stamps
`code_generated_at`/`tags_extracted_at` so the INSERT/UPDATE triggers **skip** those two. Writing
`description` still fires the vectorstore outbox (no skip-marker) → re-embed. A later `update_program`
description edit re-fires all three (there's no approved artifact to preserve then).

### I2 — Program identity is `uuidv5(url|name)`; "new vs update-existing" is a deliberate curator choice
**Why.** A stable content-addressed id makes an exact re-scrape idempotent (a collision → 409, not a
duplicate). Merging into an existing program vs inserting a new one is a judgment the curator makes at
review time (aided by the URL-overlap duplicate hint), not an automatic guess.

---

## Rescraper

### R1 — The rescraper EDITS the description; it does not re-scrape from scratch
**Why.** A full re-scrape is non-deterministic and would discard curator hand-edits and reword
unchanged prose. The freshness system already holds the new source text and the exact changed hunks
(with triage's per-hunk notes), so the right model is a **minimal patch** to the existing description.
**Rejected.** Re-running the scraper with the old description as context — still drifts far from the
curated original and re-derives everything.
**Consequence.** It shares the scraper's writing rules verbatim (`shared_writing.py`). The
freshness diff tells it *where* to look, but it fetches the current sources itself (see
[rescraper.md](rescraper.md#capabilities)), so the facts it writes come from the live pages.

### R2 — Program-atomic: one decision for all the program's changed sources
**Why.** The description is synthesized from all sources; per-source updates could produce conflicting
rewrites. One `outcome` for the whole program keeps the edit coherent.
**Consequence.** If the agent abstains (`needs_human`) it does nothing special per hunk — it just
records why and leaves the program flagged for a human.

### R3 — Auto-apply, but revertible and fully audited
**Why.** The value is zero-touch freshness; the safety net is that every write is reversible and every
outcome (including the no-ops) is recorded. No confidence-gated hold-back — the guardrail is revert +
audit, not a pre-write filter.
**Rejected.** Propose-then-approve as the *only* mode (slower, defeats auto-apply); a "too-big-a-change"
auto-downgrade guardrail (unnecessary — revert covers it).

### R4 — A revision history table is the backbone; the hunk-impact view is derived
**Why.** Revert needs the prior description stored anyway, so `funding_program_revisions` is the source
of truth; the "how did this change the description" view is derived from a revision's `triage_refs`.
Attaching a program-level diff to N hunks would fragment and drift.
**Consequence.** Full text per version (not diff-encoded) → lossless, trivial revert. A revert stores
the pre-update source anchors so it can resurface exactly the change it undoes.

### R5 — No confidence self-rating
**Why.** A model's self-rated confidence didn't earn its keep — it doesn't change the apply path
(revert + audit handle mistakes) and invites the model to hedge instead of deciding.

### R6 — Description-writing rules are shared with the scraper (single source)
**Why.** A served description must look identical whether first written or later edited. The
`<BESCHREIBUNG>`/`<STIL>`/`<KONTAKTDATEN>` blocks live once in `shared_writing.py`; both agents splice
them in, so they cannot drift.

### R7 — The rescraper may add/replace/remove references, but two invariants are code-enforced
**Why.** Reference upkeep (a newly-linked binding PDF; a dead main URL that moved) is real curation
work the agent can do, and triage already routes "new reference" changes to it. But references are
load-bearing (identity URL, freshness monitoring), so a mis-judgment must not be able to orphan a
program. **Consequence.** `apply_rescrape` enforces a single **floor** (≥1 reachable source always
remains; "all dead" → `needs_human`, never orphan). There is deliberately **no removal-age gate in
the apply layer**: eligibility is pushed *upstream* into what "Offline" means (see R9) — the rescraper
only ever runs against a source that has already settled to Offline, so a down source it's asked to
remove is genuinely, repeatedly dead by construction. The graph's `validate` node URL-probes every
new/replacement link and drops 404/410s. Reorder/split/rename/delete stay out of scope.
**Rejected.** A full-list source emit like the scraper's — an omitted source would become an
accidental deletion (the LLM-omission failure mode); explicit add/replace/remove deltas make an
omission a safe no-op. Also rejected: a wall-clock "removable after N days offline" gate — replaced
by the settle-based Offline definition (R9), which is what "durably down" should have meant anyway.

### R8 — Everything the agent touches is revertible → the human is a reviewer, not a gate
**Why.** The gate only ever existed because some actions were irreversible. Make them reversible and
the gate dissolves. **Consequence.** Removals are **soft-deletes** (`deleted_at`, history kept);
every revision snapshots the full `sources_snapshot` plus a `source_changes.refs` name map. Revert is
**per-item, not per-version** (`revert_revision_item`): the curator undoes exactly one part of a
change — drop a single added reference, restore a single removed one, reverse a replace, or roll the
description back to its prior text — because a rescrape often bundles a good edit with one the curator
disagrees with, and all-or-nothing restore forces a bad trade. Each partial revert is itself recorded
as a `revert` revision, so it too is re-revertible. Agent changes auto-apply, then surface for
**post-hoc review** (`reviewed_at` / « Bestätigen » / the „Ungeprüft" filter) — inspect-and-correct,
never block. The only remaining human-only cases are where the agent has nothing valid to apply
(split, undiscoverable repair → `needs_human`), not a safety gate we imposed.
**Rejected.** Whole-version restore as the only revert (`revert_description`, still available at the
API but no longer the UI's model) — too coarse; the per-reference / per-description granularity is
what a reviewer actually reaches for.

### R9 — Offline programs get their own trigger; repairs are link-discoverable only
**Why.** Unreachable sources never reach the rescraper via triage (triage fires on *content change*,
not reachability), so Offline programs would never be addressed. **Consequence.** The
freshness worker enqueues a **cooldown-guarded** rescrape for a program with a settled-Offline
source. **Rejected.** Giving the agent web search — a bigger dependency/cost; instead it follows links
from *reachable* pages, including **climbing the dead URL's own parent path** on the same host
(`…/a/b` → `…/a` → root) to find the nearest live page and re-discover the moved link — which covers
the common moved-subpage case; a domain/subdomain change or no matching link → `needs_human`, kept and
flagged. This is prompt-only: `scrape_page` already fetches arbitrary URLs and `validate` drops
404/410 candidates, so no new tool was needed — trimming a *known* dead URL (verified by fetching) is
allowed, inventing paths is not.

### R10 — "Offline" means *settled*-unreachable, not "one probe failed"
**Why.** `classify` originally flipped a source to `unreachable` the instant its latest check missed,
while content drift already required `FRESHNESS_SETTLE_K` consecutive confirmations. That asymmetry
meant a single transient blip (one sweep's server hiccup) marked a long-healthy source — and its whole
program — Offline, triggered the rescraper, and (under the old design) started a removal clock.
**Consequence.** Reachability now settles like content: a source that *was* reachable must miss K
consecutive checks before it's Offline (K = 3 ≈ 3 days at the default 24 h cadence); a source that was *never* reachable is Offline
on its first miss (nothing to wait for). "Offline" therefore means "genuinely, repeatedly down," so
**every** Offline source is safe to hand the rescraper — which is why R7's separate removal-age gate
could be deleted (eligibility is now baked into the definition). **Rejected.** A wall-clock "N days
offline" threshold — it conflates *when the badge shows* with *when removal is allowed* and needs a
second timer; a consecutive-miss settle count reuses the existing mechanism and is what "durably
down" actually means.

### R11 — A *major* change is gated (human approves); everything else is auto-applied + acknowledged
**Why.** The pipeline auto-applies changes and lets a human review *after* (R8) — right for routine
drift, but a redesign or a hijack/defacement shouldn't be auto-triaged/rescraped into the live program
(reversible ≠ un-seen). So a small, principled set needs a real **gate**. **Consequence.** Two queues,
sorted by one invariant — *did the system apply the change?* **Acknowledge** („Ungeprüft") = it applied
a revertible change (description/reference), confirm at leisure. **Gate** („Handlungsbedarf") = it
applied *nothing* and needs a decision: a **major** source change, or any `needs_human` deferral
(undiscoverable repair, all-sources-dead, ambiguous/off-topic). A major change is detected by
**deletion ratio** — `removed_lines / anchor_lines ≥ FRESHNESS_MAJOR_DELETION_RATIO` (default 0.8) with
an absolute floor — measuring how much of the *known-good* content vanished. **Rejected.** Counting
*hunks*: a full replacement diffs as ONE giant hunk (fewest hunks in the worst case — the metric is
inverted), and it would gate a large *addition* (a new news section) which deletes nothing. Deletion
ratio ignores additions by construction and catches redesign + hijack regardless of hunk shape. A
major change freezes the program (old content keeps serving); the curator **Genehmigt** (→ rescrape
updates the description from the new content) or **Verwirft** (→ accept as baseline, description kept;
a genuine hijack is handled by removing/replacing the reference).
