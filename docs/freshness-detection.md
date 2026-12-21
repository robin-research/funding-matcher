# Freshness / obsolescence detection

Detect when a live funding program's **source** (its referenced pages / PDFs) has
genuinely diverged from what we scraped, and flag it **obsolete** — without the
false positives that naive whole-page hashing produces. The worker only *marks*;
it never scrapes, promotes, or creates jobs.

## Why history-based

Hashing the whole normalized page and flagging on the first difference flags a large share of
programs within a day, because pages carry volatile chrome (dates, news teasers, counters).
Content *slicing* was rejected — it drops real signal as well as noise. Instead the detector keeps the full-content signature and uses a **history +
classification** approach: a single check can't tell a real change from noise, but the
*pattern over time* can.

## Per-source (per-Referenz) tracking

The worker tracks each **Referenz** (`source_meta.sources`, the URLs the curator sees/edits
— no `url` fallback) individually in `program_source_freshness`: its own anchor sig +
**anchor content**, last-successful sig + **content**, rolling history, and per-source
status (`classify`). All of a program's references are checked together in **one sweep**.

The **program level** is just the **worst-of the per-source statuses** (`is_obsolete` +
`source_check_status`) — no aggregate grid or combined signature. "Does this program have
a problem?" is the badge + filters; the curator opens it to see **which reference** (the
per-source 8-box grids) and **what changed** (the diffs). Editing references or
promoting-as-update reconciles/drops per-source rows so the worker re-baselines.

Storing anchor + last content lets the opened card show the **nature** of a change
(`src/freshness/diff.py`): HTML → a **git-style unified diff** (difflib; no cosmetic
judgement — too ambiguous). A **PDF we can read** is extracted to text (`pypdf`, pinned EXACTLY —
the extracted text *is* the signature) and diffed **just like HTML**, so hunks, ignore rules and
the change-triage agent all apply; one we **cannot** read (scan / encrypted / corrupt / broken
fonts) keeps a byte snapshot (`method=pdf_bytes`), where we can only report **that** it changed.
A PDF re-issued with identical text (new `/ModDate`, different bytes) is deliberately **not** a
change — it's recorded as `pdf_reissued_at` and shown, never queued (rationale — why pypdf is
pinned and text is the signature — in `docs/design-decisions.md`). No LLMs. Read via
`GET /ingest/programs/{id}/sources`; shown **inline in the Referenzen editor** (each
reference gets a status badge, 8-box grid, verdict/summary, and an on-demand diff). A source's
**Offline** badge tooltip carries `unreachable_since` („Offline seit …") — stamped when a source
first *settles* to Offline (see the settle rule below), preserved while offline, cleared on recovery.
A single transient blip never shows as Offline at all, so the badge always means a durable outage. The Bestehende-Programme list is
curator-**sortable** (name A–Z / zuletzt geprüft / zuletzt bearbeitet / erstellt; `list_programs`
`sort` param).

**Curator „harmless" marks (`src/freshness/suppress.py`).** Some real changes are irrelevant
recurring chrome — a stock ticker, opening hours, a news teaser. The curator marks such a diff
**hunk** *Ignorieren*, and we store a **context-anchored** rule on that reference: the stable
lines just before/after the volatile slot + a bounded gap. Before hashing (and diffing) we drop
each rule's slot via `suppress.apply`, so those changes stop flipping the signature — *only* for
the slot the curator vouched for. Safety by construction: the drop can never exceed the marked
gap + slack, so a drifted/mislocated context shrinks what's dropped but never runs away and eats
real content. Rules are **curation**: they survive a re-baseline (unlike freshness state, which the
sweep re-derives) and travel with the reference (dropped when its URL changes). The full curator
workflow (per-hunk Ignorieren/Übernehmen, self-heal, the audit log, whole-source resolve) lives in
**`docs/curator-change-review.md`**; the automated equivalent in `docs/change-triage-agent.md`.

**Editing references reconciles history granularly** (`_reconcile_source_freshness`): a
reference whose URL was removed/changed loses its history (the worker baselines the new
URL fresh; the UI warns before save), while a surviving reference keeps its history and is
re-anchored to its last-seen content (the curator reviewed → accept current). So different
references legitimately end up with different-length histories, all handled per source.

**New programs** aren't checked synchronously — a promoted program has `source_checked_at
= null`, so the worker (which selects never-checked first, polling every 30 s) baselines it
within a minute or two. Effectively prompt without coupling the promote path to HTTP.

## Core model

Two stored things **per source** (the program level is just the worst-of their statuses):

- **Anchor** — the combined content signature *as of when the program was last
  curated* (scrape→promote, or edit). It is **permanent**: never pruned, never
  overwritten by drift. Reset only on re-curation (edit / promote-as-update /
  re-scrape → re-baseline). Comparing today's value to the anchor answers the real
  question: *has the source diverged from what our stored description is based on?* —
  and it still works if the program hasn't been rescraped in 60 days.
  - The worker sets the anchor on first sight; the baseline command sets it in bulk.
- **Rolling log (`history`)** — the recent sequence of per-sweep signatures
  (bounded, last **N = 30**). Drives stability analysis and the UI. Pruned; the anchor
  lives outside it so pruning never loses the reference.

### Per-sweep signature (the "token")
Each sweep, fetch all of a program's reference URLs (`source_meta.sources[].url`, else
`url`) and reduce the program to **one token**:
- **content hash** — SHA-256 over the sorted per-source fingerprints, when every source
  was reachable and verifiable. HTML fingerprint = hash of normalized visible text; PDF
  fingerprint = hash of the **extracted text** when readable, else of a byte snapshot
  `len=<bytes>;sha=<hash>` (the byte sha is kept alongside as an informational marker only —
  folding it into the signature would flag every cosmetic re-export).
- **`UNVERIFIABLE`** — any source is JS-thin or bot-blocked and can't be read for free.
- **`UNREACHABLE`** — any source failed to fetch (and none were unverifiable).

**Anti-bot Layer-1.5 retry.** Access-denied statuses (`401/403/429/451`) mean a real page
is there but a WAF blocks our non-browser TLS/HTTP-2 fingerprint (e.g. Akamai „Access
Denied") — so they map to **unverifiable**, not unreachable, and get **one retry with a
real browser fingerprint** via `curl_cffi` (`impersonate=chrome`). That recovers passive
fingerprint denials without a headless browser.
Each failed check records a **reason** in its history entry (`HTTP 403 – blockiert`,
`Zeitüberschreitung`, …), shown when hovering that box in the UI grid. Tunable via
`FRESHNESS_IMPERSONATE` (profile) / `FRESHNESS_IMPERSONATE_ENABLED=0` (off).

**Embedded-content-island recovery (Layer 1.6).** Before a JS-thin page is declared
unverifiable, we try to recover a signal from the response itself: many server-rendered
frameworks (Next.js `__NEXT_DATA__`, Nuxt 3 `__NUXT_DATA__`, `application/ld+json`) ship
the real content as a JSON blob the visible-text normalizer can't see. We hash that island
instead — **conservatively**: take only the content sub-tree (Next: `props.pageProps`), drop
a narrow denylist of infra/build keys (`buildId`, `nonce`, `csrf`, session/trace ids — the
false-positive sources, never content-ish names like date/amount), and require the payload
to be substantial (`FRESHNESS_ISLAND_MIN_BYTES`, default 600 B). Anything ambiguous stays
„Manuell" — a safe home is better than a wrong auto-signal (false negative). Every recovery
is logged (`recovered content island (__NEXT_DATA__, N B) for <url>`), so the recovered set
is auditable and the residual true-SPA count is visible. Toggle with
`FRESHNESS_ISLAND_ENABLED=0`. Only genuine client-rendered SPAs (no island) and active JS
challenges remain unverifiable → the SGAI layer.

**SGAI escalation (Layer 2 — `src/freshness/sgai.py`).** The true residual — HTML sources
still „Nur mit JavaScript lesbar" after the free layers — is escalated to SGAI, which renders
the JavaScript and returns Markdown we hash into the **same** history / `classify()` / diff
pipeline. Chosen over a self-hosted headless browser because it adds no dependency and, over
the small residual, costs only ~1 credit per source per cadence (SGAI `scrape`, never
`extract`). It runs **inline in the per-source pipeline** (`worker._check_source`): the moment
a basic check returns „Nur mit JavaScript lesbar", that reference is SGAI-rendered in the
**same pass** — atomic, no separate job or phase. On by default (`FRESHNESS_SGAI_ENABLED=1`).
Selection is deliberately narrow:

> a source is SGAI-checked iff `source_type='html'` AND `status='unverifiable'` AND its last
> reason is either „Nur mit JavaScript lesbar" OR a hard bot-block („…blockiert", which
> curl_cffi already failed to pass — SGAI's browser sometimes can). PDFs (byte-hashed) and
> empties are excluded; SGAI renders pages, not PDF bytes.

Two safeguards: (1) once SGAI anchors a source it rides the **`sgai` track** — re-rendered on
its own `FRESHNESS_SGAI_INTERVAL_S` (**default 0 = every time the program is checked**, as regular
as free pages; raise to render less often if credits get tight) and the basic HTTP check is
skipped in between (it would just see JS again and flap it to unverifiable); (2) a **give-up
budget** — after `FRESHNESS_SGAI_MAX_FAILURES` (default 3) **hard** failures the source becomes
**`manual`** (human-only, „Nur manuell" chip). A *hard* failure is „rendered but unusably thin"; a
**transient** error (API/network/rate-limit) does **not** count toward give-up and keeps the
source on the `sgai` track (so a rate-limit blip can't retire a good JS page). `manual` is **not
permanent**: it re-attempts SGAI on `FRESHNESS_MANUAL_RETRY_S` (default 30 days) — a success
brings it back to `sgai`, a failure just resets the timer. The opened card shows an „SGAI" chip on
SGAI-rendered references. Needs `SGAI_API_KEY` in the worker container.

**Baseline runs the same pipeline** — including inline SGAI — so a fresh re-anchor resolves
the JS set up front (~1 credit per JS source) instead of leaving it „Manuell" until the next
monitoring sweep. Set `FRESHNESS_SGAI_ENABLED=0` before a throwaway reset to skip the spend.

### `classify(anchor, recent_log)` — pure, separate, unit-testable
Returns `ok | obsolete | unreachable | unverifiable`, split by token type so
short histories (1 / 2 / 3+ entries) behave sensibly:
- **latest** entry is `~` → **unverifiable** (a JS page is JS on check 1 — surfaces at once,
  and being non-obsolete it auto-clears on recovery).
- **latest** entry is `×` → **unreachable** only once it *settles*: a source that was ever
  reachable must miss the **last K = 3 consecutive checks** before it flips to Offline (a lone
  blip is treated as transient and judged by content instead); a source that was **never**
  reachable (no known-good snapshot) is Offline on its first `×` — there is nothing to wait for.
  This mirrors the content-drift settle below, so an availability badge means a *durable* outage,
  not a single hiccup.
- latest content **== anchor** → **ok** (stable or recovered).
- latest content **≠ anchor**: flags **obsolete** once the **last K = 3 content checks all
  differ from the anchor** — the page left the known-good snapshot and hasn't returned to
  it. Availability blips (`×`/`~`) are filtered out before the K check, so an outage
  mid-window doesn't reset it. Otherwise (fewer than K differing, or the anchor value keeps
  reappearing) → **ok** — still an amber letter in the grid, just not yet flagged.

Two properties fall out for free. **Persistence:** a one-off flip (`AAAAB`) never reaches K,
so it can't flag obsolete. **Churn folds into obsolete, not a separate state:** a page that
keeps changing (`ABCDEF`, or `BCBC` that never returns to the anchor) trips the K rule and
reads **Veraltet** — the same actionable bucket as a settled change, because from the
curator/agent's side both mean "the content moved, judge it." The one exception is a flap
that keeps *touching* the anchor value (`ABAB`): the anchor still represents the page, so it
stays **ok**. `classify` decides only *that* the content moved, never *whether* the move is
meaningful — that judgment needs the diff + the program description and belongs to the
curator (or the change-triage agent that auto-processes the obsolete queue). Tunable: `K`
(settle window, default 3 → K × the check cadence: ~3 days at the default 24 h cadence, for BOTH content drift and
reachability), `N` (log length, 30). A previously-reachable source rides out < K transient misses; a
never-reachable one flips on the first miss (nothing good to protect).

### Status → flags
| classify | `is_obsolete` | `source_check_status` | UI |
|---|---|---|---|
| ok | false | null | (fresh) |
| obsolete | true | `changed` | „Veraltet" |
| unreachable | **false** | `unreachable` | „Offline" (red) — stays monitored, auto-recovers |
| unverifiable | false | `unverifiable` | „Manuell" (grey) |

Only a persisted **content change** rests a program (`is_obsolete`, until re-curated).
`unreachable` keeps being monitored so a temporary outage/block clears on its own.
Filters: **Alle · Veraltet · Offline · Manuell · Ungeprüft · Ausgeblendet · Handlungsbedarf**
(Manuell = `unverifiable`; Ungeprüft = applied changes awaiting acknowledgement; Handlungsbedarf =
the human-gate queue, see below).

### Major-change gate (`Handlungsbedarf`)
A content change where **most of the known-good content vanished** — `removed_lines / anchor_lines ≥
FRESHNESS_MAJOR_DELETION_RATIO` (0.8) with an absolute floor — is a **major** change: the fingerprint
of a site redesign or a hijack/defacement. It is keyed on *deletion* on purpose, so a large **addition**
(a new news section deletes nothing) never trips it. A major change stamps `major_change_at` on the
source and is **NOT auto-triaged/rescraped**: the program freezes (old content keeps serving) and moves
to the **Handlungsbedarf** (action-required) queue for an explicit human decision — *Genehmigen*
(→ rescrape updates the description from the new content) or *Verwerfen* (→ accept as baseline,
description kept; a real hijack is handled by removing/replacing the reference). This queue also holds
every `needs_human` deferral. Everything the system *did* apply goes to the lighter **Ungeprüft**
(acknowledge) queue instead — see [design-decisions.md](design-decisions.md) R11.

**unverifiable** is the SGAI-escalation target (see §"Layer 2"; SGAI renders the JS
page and we hash its extracted text, not a full re-scrape, so it doesn't churn). There is no separate „Instabil"
state: a churning page is just **Veraltet** until a curator either accepts the change or
suppresses the recurring part with an **Ignore rule** (which drops those lines before
hashing, so the suppressed signature settles back onto the anchor and the source returns to
**Aktuell**).

## Concurrency & rate limiting
The sweep runs on a **bounded thread pool** (`FRESHNESS_CONCURRENCY`, default 8) — each due
program is processed by a pool worker, so distinct funder domains are fetched in parallel. The
`FRESHNESS_REQUEST_GAP_S` gap (default 1 s) is applied **per host**, not globally: a small lock
reserves each host's next slot (no sleeping while held), so two requests to the *same* site stay
≥ 1 s apart while unrelated domains never block each other. This turns a ~1 h serial sweep of the
whole corpus into minutes, bounded by the busiest single domain and the pool size, without being
any less polite to an individual funder. Set `FRESHNESS_CONCURRENCY=1` for fully serial
behaviour. Safety: programs are independent rows (no cross-program write contention); each pool
thread owns its own Supabase + httpx client (postgrest's sync client isn't thread-safe to share);
a failing program is isolated + logged, never sinking the batch. The same pool runs the
`baseline` (non-`--reset-only`) pass.

**SGAI is gated separately.** SGAI is a single account-level API with its own rate/concurrency
limit — unrelated to the target host, so the per-host throttle doesn't bound it. A global
semaphore (`FRESHNESS_SGAI_CONCURRENCY`, default **1**) caps concurrent SGAI renders across all
pool threads, held around the paid call only (the free HTTP sweep still runs full-width). This
matters because a rate-limit error is caught as a *render failure* and counts toward the
`FRESHNESS_SGAI_MAX_FAILURES` give-up budget — so uncapped bursts could wrongly push good JS pages
to `manual`. The default of 1 renders one page at a time; raise it only if your plan allows.

## Excluding a reference from monitoring
Not every listed **Referenz** is really a *source* of the description — some URLs are informational.
A curator can flag such a reference `check: false` on its `source_meta.sources` entry (the „Frische
prüfen" toggle in the references editor); `_extract_sources` then **skips** it, so it stays on the
program (still shown) but is never freshness-checked, and its `program_source_freshness` row is
pruned on the next sweep (no more obsolete noise from it). The **main** reference (index 0 = the
program's link) is always checked regardless of the flag.

## Worker behaviour
- **Selection**: programs that are due (`source_checked_at` null or older than the interval),
  least-recently-checked first. **Obsolete programs are re-checked too** — so the
  curator always reviews the CURRENT diff (further changes keep it fresh; a revert to the anchor
  auto-clears it). A per-hunk accept seeds a **settled** grid (A + K·current → „ABBB") so a
  still-changed source stays „geändert" under re-checking instead of flickering through the settle
  window (see docs/curator-change-review.md).
- **Baseline** (a source without anchor, or the baseline command): set the source's `anchor_sig` =
  token (if a content hash), `history = [token]`, status from the token.
- **Monitor** (anchor set): append the token to the source's `history` (trim to N), run
  `classify(anchor, history)` per source, then roll the sources up into the program's status /
  `is_obsolete` / `source_changed_at` / `source_checked_at` (worst-of).

## Data model
- **`program_source_freshness`** — one row per program and reference URL: `anchor_sig` /
  `anchor_at` / `anchor_content` (the permanent anchor), `last_sig` / `last_content` /
  `last_success_at` (last successful check), `history` (rolling log of `{at, sig, reason}`, last N),
  `status` (null = ok, `changed`, `unreachable`, `unverifiable`), `method` (how it was last verified:
  `direct`, `impersonate`, `island`, `sgai`), the SGAI track (`check_mode`, `sgai_checked_at`,
  `sgai_failures`), the curator's `ignore_rules`, and `unreachable_since`.
- **`funding_programs`** keeps only the roll-up: `is_obsolete`, `source_check_status`,
  `source_changed_at`, `source_checked_at`.

Re-curation (edit / promote-as-update) clears the flag and resets the anchors, so the worker
re-baselines the refreshed sources.

## Baseline command (bootstrap "start tracking from now")
Programs loaded from a seed or an older scrape have no scrape-time anchors. The **baseline
command** `python -m src.freshness.baseline` sweeps
every program once, sets its anchor + initial history, and marks it **fresh** (geprüft),
**unverifiable**, or **unreachable** — resetting any stale `is_obsolete` state.
Idempotent and re-runnable. Free (no SGAI). Same evaluation code as the worker's
baseline path.

## API
- `GET /ingest/programs` lists programs with their roll-up status; its filters (`obsolete`,
  `unreachable`, `unverifiable`, …) back the curation panel's filter buttons.
- `GET /ingest/programs/{id}/sources` returns the per-source freshness rows (history, anchor,
  status, ignore rules) for the opened program card.

## UI — change history per reference
In the opened program card, each reference shows a status badge (**Aktuell**, **Geändert**,
**Offline**, **Manuell**) and its recent checks as a row of letter boxes (oldest left, newest right):
- distinct content signatures → letters `A, B, C…`; the **anchor** is a muted `A`, a *different*
  signature renders **amber** (a change point);
- an unreachable check is a red `×`, an unverifiable (JS) one a grey `~`;
- e.g. `AAAA` stable, `AAAB` a recent change, `ABAB` noise, `AA××AA` down two checks then back.

Each box shows its time and reason on hover. The program row carries the worst-of badge
(e.g. „Veraltet").

## Related subsystems

Freshness *detects* drift; several sibling subsystems act on it. Each has its own doc:

- **Curator change review** — how a human resolves a flagged change (per-hunk Ignorieren/Übernehmen,
  suppression rules, the „Übernommene Änderungen" audit log): `docs/curator-change-review.md`.
- **Change-triage agent** — the robot curator that auto-triages the obsolete queue (keep / adopt /
  ignore per hunk, event-driven per program): `docs/change-triage-agent.md`.
- **SGAI escalation** — the second layer for JS-only (`unverifiable`) sources: §"Layer 2" above +
  `src/freshness/sgai.py` (on by default).
- **Design rationale** for the load-bearing choices (K/N settle, worst-of aggregation, PDF text as
  the signature, event-driven triage): `docs/design-decisions.md`.

## Operating it
The worker runs continuously (`docker-compose.freshness-worker.yaml`; env in `docs/CONFIGURATION.md`).
`uv run python -m src.freshness.baseline --reset-only` re-anchors every source (used after a schema change or to clear stale state);
see `docs/operations.md`. `uv run python -m src.assistants.change_triage.run` drains an existing obsolete backlog once — steady-state triage
is then event-driven.
