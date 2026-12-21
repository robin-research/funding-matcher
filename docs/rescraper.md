# Rescraper agent

When a monitored source changes and the [change-triage agent](change-triage-agent.md) keeps a hunk
as **meaningful**, the rescraper updates the program's **description in place** — an *editor*, not an
author. It takes the existing curated description + the kept diffs (with triage's per-hunk notes) +
the new source text and makes a **minimal, targeted** edit, so the description never drifts far from
the curated original the way a full re-scrape would.

It shares the `<BESCHREIBUNG>`/`<STIL>`/`<KONTAKTDATEN>` writing rules **and** the `<LINKS_UND_PDF>`
reference judgment with the [scraper](../src/assistants/scraper/README.md) (via
`src/assistants/shared_writing.py`), so a served description reads the same whether first written or
later updated, and both agents agree on what counts as a valid reference. Beyond the description, the
rescraper may also **maintain the reference list** — see *Reference authority* below.

## Where it sits

```
freshness worker  ──obsolete──►  outbox-triage  ──keep (meaningful)──►  outbox-rescraper
   (periodic sweep) ──unreachable (settled)──────────────────────────►  (update / accept / defer /
                                                                        repair references)
```

Fully event-driven, no scheduled jobs. Two triggers: the triage runner calls `enqueue_rescrape(program_id)`
when it keeps a hunk (content change); and the freshness worker enqueues a **cooldown-guarded**
rescrape when a source is *settled-unreachable* (offline repair). The resident `outbox-rescraper`
worker (`src/freshness/rescrape_worker.py`) drains `program_rescrape_outbox`. `run.py --dry-run` is
the manual entry point.

## The decision (program-level)

One `outcome` for the whole program (all changed sources + all kept hunks together):

| outcome | what the agent decides | apply effect |
|---|---|---|
| `updated` | the change touches the description → returns the full updated Markdown | write via `update_program` (re-fires **codegen + tags + embedding**), snapshot a revision, re-anchor every source, clear *Veraltet* |
| `no_change_needed` | the change is page furniture / already covered (triage safety-net) | no text write; accept the new source state (re-anchor + clear *Veraltet*); audit revision |
| `needs_human` | can't decide safely (ambiguous, program lifecycle e.g. *ausgelaufen*, unreadable reference) | nothing changes — the program stays flagged; audit revision records why |

Structured output is `EmitRescrape { outcome, title, description?, notes, add_sources,
replace_sources, remove_sources }` — there is **no confidence field** (see R5 in design-decisions.md). `updated` means
"description **and/or** references changed". The validators self-correct: an empty `description` becomes `null`, and an `updated` that
would apply nothing is downgraded to `needs_human`.

## Reference authority

Beyond the description, the rescraper may **add / replace / remove references** — reusing the
scraper's `SourceRef` and `<LINKS_UND_PDF>` judgment, and its URL-reachability check (the graph's
`validate` node probes each new/replacement URL and drops any that 404/410, so a hallucinated link
can never be applied). Two invariants are enforced **in code** (`apply_rescrape`), not left to the
model:

- **Floor** — at least one *reachable* reference must remain. The last reference can never be
  removed; if **all** sources are dead and none is replaceable → `needs_human`, references kept, the
  program stays in the list flagged *Offline*. It is never auto-orphaned.
- **Settled-Offline eligibility** — the rescraper only ever runs against a source the freshness
  layer has already declared *Offline*, and "Offline" itself is settle-gated (`classify`): a source
  that was reachable must fail `FRESHNESS_SETTLE_K` (default 3, ≈ 3 days at the default 24 h cadence) consecutive checks before it
  counts as Offline — a single transient miss never flips it. So there is **no separate removal-age
  gate**: by the time the agent sees a source it is genuinely, repeatedly down, and removal is
  eligible by construction (only the floor above still guards it). Removal is otherwise for genuine
  duplicates / off-topic sources; a repairable Offline source should be **replaced**, not removed.

Reordering, splitting, renaming, and program-delete are **not** the rescraper's authority (a split
or a domain-gone repair → `needs_human`). There is no web search: a replacement is only found when
it's **link-discoverable** from a reachable page.

**Repairing a dead URL (parent-path climb).** Before removing an Offline source, the agent tries to
*repair* it: with `scrape_page` it walks the dead URL's own ancestors — trim the last path segment,
step up to the root (`…/bingo/was-wir-foerdern` → `…/bingo` → `…/`) — **on the same host** (a domain
or subdomain change is a `needs_human`, not an auto-repair). The first reachable ancestor is scraped
for the moved page's new link, and a candidate is accepted only if it's reachable **and** clearly
belongs to the *same* program (name / topic / old slug match); otherwise `needs_human`. This is
enabled purely by the prompt — `scrape_page` already fetches arbitrary URLs, and the `validate` node
still drops any 404/410 candidate. Trimming a *known* dead URL to its parent is allowed (it's verified
by fetching); inventing arbitrary new paths is not.

**Everything is revertible — per item.** A removed reference is **soft-deleted** (`deleted_at`, kept
with its monitoring history); every revision stores the full `sources_snapshot` and a
`source_changes.refs` name map. The curator reverts **one part at a time** (`revert_revision_item`):
undo a single added reference, restore a single removed one, reverse a replace, or roll the
description back to its prior text — so a rescrape that bundles a welcome edit with an unwelcome one
isn't an all-or-nothing choice. So there is no human *gate* — only post-hoc review (below).

## Capabilities

Same as the scraper: the SGAI tools (`scrape_page`/`extract_page`) and the budget **tiers**
(`sparsam`/`standard`/`gruendlich`, **default `standard`**, `config.yaml`). It **fetches the program's
sources fresh** rather than trusting freshness's stored `last_content` — the freshness diff tells it
*what changed / where to look*, but the current facts come from an actual fetch. Order: read the
existing sources cheaply (`scrape_page` = 1 credit each), then repair any Offline source by
parent-path climbing. `extract_page` (5 credits) is reserved for a long binding PDF whose exact facts
can't be read cheaply. Because this is fetch-heavy, the tier budgets are sized for it — **sparsam 5 /
standard 20 / gruendlich 40** credits (one cheap fetch per source + climbing headroom); when the
budget can't cover a large program, it does the important part and defers the rest to `needs_human`.

## Fault tolerance

- **Optimistic concurrency.** The agent judges the diff at job time; `apply_rescrape` re-checks a
  `base_sig` over the changed sources' diffs before writing. If a page moved since, it raises
  `RescrapeConflict` and the worker retries (until `p_max_attempts`) so the agent re-judges the fresh
  diff — a stale edit never clobbers a newer change.
- **Retry / dead-letter.** `claim_program_rescrape_outbox` is skip-locked, reclaims stale claims, and
  gives up after `p_max_attempts`; a failed job is unclaimed (`mark_error`) and retried. A sustained
  LLM outage just leaves the program flagged (safe) until it recovers.
- **Dedup.** `program_rescrape_outbox` has a one-pending-per-program unique index; triage only
  enqueues on a *genuine* change (it skips unchanged diffs via `triage_sig`), so an abstaining
  rescraper is not re-fired in a loop.
- **Loop-safety.** An `updated` re-anchors sources (anchor = current) → next sweep sees no change →
  no obsolete → no triage → no rescrape. The description write re-fires codegen but not freshness.

## Audit & revert

Every outcome is recorded in **`funding_program_revisions`** (append-only). Rows with a non-null
`description` are revertible versions (`updated`, `curator`, `revert`, `baseline`); null-description
rows are the audit entries (`no_change_needed`, `needs_human`) carrying the agent's `notes`. Each row
stores `triage_refs` — the sources it consumed, **with their pre-update anchor** so a revert can
resurface the change.

`revert_revision_item(program_id, revision_id, kind, url=None)` appends a new `revert` revision
(written through `update_program`, so codegen/tags/embedding re-fire) that undoes **one** part of the
target revision: `kind='description'` rolls the served text back to the description that preceded that
revision; `kind='source'` inverts just its change to `url` (drop an added ref, restore a removed one
with its title/type reconstructed from `source_changes.refs`, or reverse a replace matched on either
side). Each partial revert is recorded and re-revertible. (`revert_description(...)` restores a whole
version; the UI uses the per-item revert.)

Every program starts with an `origin='baseline'` revision — its text as first stored. Without that
floor the *first* later change has no predecessor to diff against, so `description_diff` is null and
the UI falls back to showing the plain new text („Beschreibung ansehen" instead of „Änderungen
ansehen") with no revert. See *Invariant: every program has a baseline revision* in
[operations.md](operations.md).

In the admin UI (`Bestehende Programme` → expand a program), the **„Änderungsverlauf"** is its own
card and is the unified history of program changes — **description *and* references, human *and*
agent**, all revertible. Each entry has the `title` + note, an origin icon (🤖 rescraper / ✏️
curator / ↩ revert), the **description diff** (added lines on a green marker, removed on a red marker
+ struck through, rendered as Markdown) with a **„Beschreibung zurücksetzen"** control, and the
**reference changes** — each ref named (title; full URL on hover), marked with a grey dot (unchanged)
/ green + (added) / red − (removed), with an **„öffnen"** link and, for an added/removed ref, a
per-item **undo** arrow.

**Post-hoc review (not a gate).** An agent change starts unreviewed (`reviewed_at` NULL) and shows a
**« Bestätigen »** button + an *ungeprüft* badge; a curator confirms it over time, and it drops out
of the **„Ungeprüft"** filter in the Bestehende-Programme list. This is the whole human role for
agent actions: inspect and, if needed, correct/revert — never block. (Curator reference edits are
recorded in the same history and are equally revertible.)

**Traceability (source ↔ description).** Symmetric to the ignore rules and „Übernommene Änderungen",
each source keeps a **`rescrape_log`** — the „Bearbeitete Änderungen" trail: the hunks a rescrape
consumed and how it resolved them (outcome badge → the description revision it drove). Without it, an
`updated`/`no_change_needed` re-anchors the source and the kept hunks would vanish from its card; the
log preserves them. So a change is walkable end-to-end: *source change → triage keep → rescrape
resolution (with the description diff)*. `needs_human` leaves the diff visible, so it needs no entry.

## Operating it

```bash
# resident worker (event-driven auto-apply)
docker compose -f docker-compose.outbox-rescraper.yaml up -d
docker logs -f outbox-rescraper

# manual: inspect one program's decision without writing
uv run python -m src.assistants.rescraper.run <program_id> --dry-run

# manual: apply
uv run python -m src.assistants.rescraper.run <program_id>

# pending rescrape jobs
psql -c "select count(*) from program_rescrape_outbox where processed_at is null;"
```

Env: `RESCRAPE_POLL_S` (15), `RESCRAPE_BATCH_SIZE` (3), plus `OPENROUTER_API_KEY`, `SGAI_API_KEY`,
`RESCRAPER_*` tier overrides. See [CONFIGURATION.md](CONFIGURATION.md).

## Design rationale

See [design-decisions.md](design-decisions.md) (entries R1–R6): why edit-not-re-scrape, program-atomic,
auto-apply-with-revert, revisions-as-backbone, no confidence field, and shared writing guidelines.
