# Discriminative search parameters (offer terms) — design & pitfalls

**Not implemented.** Design notes and pitfalls for "soft" search parameters (funding amount,
duration, rate, instrument, deadline), for anyone extending the matcher. These are **not
eligibility** (see `eligibility-schema.md` for the hard knockouts); they *help the user narrow to a
good fit* and never determine whether an applicant *may* apply.

## Concept

An *offer term* describes what the program provides (Förderkonditionen). A mismatch is **not**
disqualifying — the applicant judges the fit (e.g. a €40k program is still a "good start" toward a
€100k need). So these are modeled as **user-controlled facet filters**, not auto-scored presumptions:

- **Interval / set intersection.** Numeric fields → range sliders matched by interval overlap;
  categorical → multi-select matched by set intersection; boolean → toggle. Example (amount): the user
  picks a window `[user_min, user_max]`, the program has `[prog_min, prog_max]`, **match = overlap**.
  This correctly handles both under-provision (program max below the user's floor) and over-scope
  (program min above the user's ceiling), and — crucially — **the window is the user's tolerance**, so
  we presume nothing about their flexibility.
- **Opt-in & permissive.** Every facet is **OFF by default** (no filtering until the user engages it),
  **unknown values pass** (never hide what we can't measure), and the UI **shows what was excluded**
  ("N außerhalb deines Fensters") so filtering is visible and reversible.
- **Filter, not ranker.** Facets narrow the set; **semantic relevance ranks** within it. (A
  closest-to-target secondary sort is possible but reintroduces presumption — avoid it.)
- **Seed, don't presume.** If the extractor is extended to pull the user's amount/duration from
  their description, use it to **pre-fill a slider's starting position** (a visible, adjustable suggestion),
  not to silently score.

Composes with the funnel: **hard eligibility filter → optional offer facets → semantic ranking**, all
cheap and indexed (like the Förderdatenbank's facets).

## Candidate fields
- **Amount** (the star discriminator) — range slider, interval overlap.
- **Duration** — slider; user's project length within the program's `[min, max]`.
- **Instrument** (Zuschuss/Darlehen/…) — multi-select; set intersection. Low value for a
  grant-dominated corpus.
- **Funding rate / Eigenanteil** — *optional* "mind. X % gedeckt" threshold; only if engaged.
- **Deadline** — toggle "nur offene Fristen" vs. the system date.
- **Co-financing required? (candidate, recommended)** — a simple yes/no facet ("kein Eigenanteil
  nötig"); more discriminating and simpler than a rate slider.
- **Funded cost types (candidate)** — Personalkosten / Sachkosten / Investitionen / Honorare; add only
  if the corpus states them often.

## Pitfalls — study before implementing

### Amount (the richest trap)
| Pitfall | Consequence |
|---|---|
| **Payment basis** | one-time vs. per-year vs. per-month vs. per-unit — €50k once ≠ €50k/yr × 3 = €150k. Incomparable without the basis. |
| **Per-unit amounts** | "€200 pro Kind" — the real total scales with the *project's* size, which the program doesn't know. |
| **Rate-cap interaction** | "bis €50k **und** max 80 % der Kosten" → a €40k project gets €32k. The absolute cap alone overstates. |
| **Max vs. typical** | "bis zu €50.000" is often an aspirational ceiling; the typical grant may be €8k. |
| **Tiered / conditional** | "€10k für Vereine, €50k für Kommunen" — the amount depends on applicant/project type; one indexed number can't hold it. |
| **Pot vs. grant** | "Fördervolumen €2 Mio." (the pot) vs. "€10k je Antrag" (what you get) — extraction easily grabs the wrong one. |
| **In-kind / non-cash** | Beratung, Räume, Qualifizierung, Preise — no euro figure; an amount filter wrongly hides them. |
| **Matching-conditional** | "bis €X, *wenn* Sie Y kofinanzieren" — contingent. |
| **Not stated** | "individuell / nach Bedarf" — very common; must pass, not be excluded. |
| **Parse ambiguity** | "T€", "Mio", "5.000" (=5000), "5,5" (=5.5), ranges, "bis"/"max"/"mind." — German number/qualifier parsing is error-prone. |

**Payment basis is metadata, not a user filter.** Store the amount structured, annotate the basis
verbatim, and be permissive when it's ambiguous:
```
funding_amount:
  min_eur, max_eur : int?
  basis            : {one_time, per_year, per_month, per_participant, per_unit, total, unknown}
  period_count     : int?      # "bis zu 3 Jahre" → 3
  is_cash          : bool      # false for Beratung / Sachleistung / prize
```
Derive a *rough* comparable total for the filter, but **always show the basis** ("€10.000 / Jahr, bis
zu 3 Jahre") and **don't exclude** when basis is `unknown`/`is_cash=false`/low-confidence.

### Duration
Which duration? (project vs. funding period vs. reporting); min vs. max; "verlängerbar" (extendable →
effectively longer); calendar-bound ("bis 2027") vs. relative ("24 Monate ab Bewilligung").

### Funding rate / Eigenanteil
The rate applies to *eligible* costs (förderfähige Kosten), not total; the Eigenanteil can be **in-kind**
(ehrenamtliche Arbeit counts), so "20 % Eigenanteil" may need no cash; and it interacts with the
absolute cap. This is why asking the user their own-funds capacity is a poor idea.

### Instrument
Mixed offers (grant + loan + Beratung, multi-value); a "Zuschuss" that's *bedingt rückzahlbar*
(conditionally repayable → not really a grant); near-useless discriminator for a grant-dominated corpus.

### Deadline
Rolling/laufend vs. fixed vs. recurring (jährlich zum 31.10.) vs. multiple Stichtage vs. "wird bekannt
gegeben"; a *passed but recurring* deadline should still show; application deadline ≠ project-start
deadline; "open now?" depends on the current date against possibly-stale data.

### Cross-cutting (dominates all of them)
- **Extraction quality is the ceiling.** Every normalized field depends on parsing messy German prose;
  because these are *filters*, a bad parse **silently excludes** a winnable program — the expensive error.
- **Staleness.** Amounts/deadlines drift; the normalized value lags (freshness helps, imperfectly).
- **Conditional values.** Attributes that depend on applicant/region/project type don't fit one indexed
  cell.

## The design principle that falls out
> **Facet filters must be *forgiving*, not strict.** Unknown / ambiguous / low-confidence / conditional
> / non-cash → **the program passes** (never hidden). Show the raw value + basis and an "N excluded"
> count so filtering is visible and reversible. Reserve hard exclusion for data that is clean **and**
> the mismatch is unambiguous.

Same false-negative-aversion as eligibility, here forced by data reality, not philosophy.

## Prerequisite
A **program-side normalization pipeline**: parse the amounts/durations/rates/instruments out of the
free-text `description` / `tags` NER strings into structured, indexed columns (with `basis`,
`is_cash`, confidence). The extraction error rate directly bounds how many good programs get wrongly
hidden — which is why the filters above must default to permissive. Calibrating on a sample of real programs before building is
advisable, to see which pitfalls are common and how much normalization machinery is worth it.

See also: `eligibility-schema.md` (the hard side), `eligibility-representation.md` (the mechanism).
