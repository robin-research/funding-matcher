# Eligibility representation for search — current approach & future options

How a funding program's **eligibility rules** are represented so the matching pipeline can decide,
for a given applicant `Project`, whether the program fits. This is a **reference / decision-support**
doc: it records how the system works, the load-bearing tradeoffs, and two alternative directions.
The alternatives were analysed but not implemented; they are kept as a starting point for anyone
extending the eligibility mechanism.

See also: `architecture.md` (system map), `program-tagging.md` (the theme/NER taxonomy),
`design-decisions.md` (taken decisions), `../FUTURE_WORK.md` (search-side future work).

---

> **Related:** the fields of the contract and why they were chosen are documented in
> [`eligibility-schema.md`](eligibility-schema.md).

## The shared contract (true for every approach)

The applicant/query side and the program side meet at **one fixed, typed schema**: `Project`
(`models/project.py`) — a few optional, strongly-typed hard-knockout fields:

`project_location_nuts:str` (hierarchical EU NUTS code, DE-only) · `project_has_started:bool` ·
`project_is_noncommercial:bool` · `applicant` (`kind`, `age`, `legal_form`, `is_gemeinnuetzig`).

- The **extractor** (`src/assistants/extractor/`) fills these fields from the applicant's free text
  (booleans are tri-state — `true`/`false`/`null`, where `null` = "not mentioned"). Its output is
  transient (not persisted).
- The **program side** encodes, per program, how those same fields decide eligibility — today as
  generated code (below). Whatever the approach, **the input contract stays these fields**;
  the question is only how the *program's rule over them* is represented and evaluated.

Result type is also fixed: `EligibilityResult` (`models/eligibility.py`) — a 3-valued
`status` (`ELIGIBLE` / `INELIGIBLE` / `NEEDS_REVIEW`) plus `violations` / `successes` /
`missing_fields` / `unmodeled_requirements` reason lists. Status rule: any violation → `INELIGIBLE`;
else any missing/unmodeled → `NEEDS_REVIEW`; else `ELIGIBLE`.

---

## Approach A — eligibility as LLM-generated code (current)

**How it works.** The **formalizer** (`src/assistants/formalizer/`) turns a program's German
eligibility prose (from `description`) into a Python function
`check_eligibility(project_data: Project) -> EligibilityResult`, emitted as a raw source string
(`structured_output.py`). It's validated by a 4-stage pipeline (`src/validation/code_validator.py`:
syntax → security AST allowlist → signature → sandboxed execution against 6 fixture projects),
self-repaired on failure (up to 3–6 retries by tier), and the source is stored in
`funding_programs.code` (via the `program_codegen_outbox` trigger + `outbox-codegen/` worker).
Regeneration re-fires on a `description` change; there is **no code version history** (overwrite in
place). At **search time** (`src/search/conformance.py`) the stored code for the candidate programs is
shipped to a locked-down Docker container (`src/runner/pool.py`: `network=none`, read-only,
`cap_drop=ALL`, mem/cpu caps) and `exec`'d against the applicant `Project`
(`code-runner/runtime_worker/main.py`).

**Strengths.**
- Maximal expressiveness — arbitrary cross-field / conditional / computed logic.
- Rich, explainable output (`violations`/`successes`/`needs_review`).
- Graceful ambiguity — non-schema criteria go to `unmodeled_requirements` → `NEEDS_REVIEW` rather than
  a wrong pass/fail.

**Known limitations.**
1. **Verifiability (the primary one).** Nothing checks that the code *faithfully reflects the rule*.
   A wrong threshold, wrong NUTS prefix, or a soft criterion treated as hard passes all four
   validation stages (which only prove the code *runs* and is import-safe) and is served silently.
   There is no human review on the live path; the LLM's interpretation is frozen opaquely in a
   docstring; there is no version history to diff. Correcting a wrong rule means regenerating (another
   stochastic roll) or hand-editing Python.
2. **Validation gap.** The execution stage degrades to a *warning* when Docker is unavailable
   (`src/validation/stages/execution.py`) → code can be "validated" without ever executing.
3. **Scale, as wired.** The retrieval stage is a shortlist, but the shipped defaults
   (`src/search/schemas.py`: `retrieve_limit = conformance_top_k = 5000`, more than a typical corpus) disable it,
   so **every** program's code runs per query — sequentially below 2000 programs, under a single ~30s
   wall-clock budget, with **no per-program timeout** and **no result caching**. One non-terminating
   program can 500 the whole query.
4. **Weak payoff, as wired.** The default `BucketedRanker` (`src/search/rank.py`) only demotes
   *confidently-ineligible* programs; `ELIGIBLE`/`NEEDS_REVIEW`/`None` share the top bucket, ordered by
   semantic similarity. So the O(N) code execution moves a bucket boundary, not the core ordering.
5. **Operational + security surface.** Running LLM-authored code — even sandboxed — needs the codegen
   outbox workers, the 4-stage validator, and the container pool with per-run rotation.

### Quick improvements, independent of the long-term choice
These do not require changing the representation:
- **Re-enable the funnel:** set `conformance_top_k` well below the corpus size so eligibility runs only
  on the top-K semantically retrieved candidates (the lever already exists; it's just turned off).
- **Add a per-program timeout** in the runner so one hang can't fail an entire query.
- **Add a cheap pre-filter** on the already-indexed structured fields (`dataset`, `themes text[]` —
  17-label controlled vocab, GIN-indexed) before the expensive stage.

---

## Near-term verifiability hardening (no rewrite) — LLM-authored eligibility tests

An **incremental** way to attack limitation #1 without changing the representation: have the LLM also
produce **eligibility test cases** for each program — `(Project fixture → expected EligibilityStatus,
with a source quote justifying it)` — and run them against the generated `check_eligibility`. A
disagreement between the code and its own tests flags the program for human review instead of being
served silently. This turns today's "does it run?" validation into a "does it decide correctly on
these cases?" check, and it composes with the existing validate→repair loop.

**Why it helps.** It gives an executable, human-readable oracle next to the code (each case carries a
justifying quote), catches threshold/boundary/NUTS misinterpretations that syntax/security/signature
checks miss, and produces regression fixtures that survive regeneration.

**Pitfall — correlated errors.** The tests are *also* LLM-generated from the *same* ambiguous source,
so a systematic misreading can yield code **and** tests that agree and are both wrong. Mitigations:
- Generate tests **independently** of the code (separate prompt/model/temperature; derive them from the
  human-facing description, not from the code's own decomposition) so the two are less correlated.
- Treat them as a **consistency/agreement signal that routes to a human**, not a proof of correctness.
- Emphasize **boundary cases** (just-above / just-below each threshold, each NUTS-prefix edge,
  each optional field present vs `null`) where misinterpretation actually bites.
- Surface disagreements on the program's admin card (ties into the FUTURE_WORK item
  "Visible enrichment failures" — `funding_programs` currently has no codegen status/error column).

This technique is **not specific to approach A** — the same generated tests are the natural acceptance
gate for approach C's DSL translation too (see below).

---

## Approach C (preferred future direction) — eligibility rules as **data**

**Idea.** Stop emitting free Python; emit a **typed, declarative constraint object** over the same
`Project` fields — comparison / set-membership / NUTS-prefix / boolean predicates combined with
`all` / `any` / `not`, plus explicit `unmodeled` markers — and evaluate it with a **single,
human-written, tested interpreter** that produces the same `EligibilityResult`.

```json
{ "all": [
    { "field": "project_location_nuts",        "op": "startswith_any", "value": ["DE2"] },
    { "field": "project_has_started",          "op": "==",             "value": false },
    { "any": [
        { "field": "applicant.is_gemeinnuetzig", "op": "==", "value": true },
        { "field": "project_is_noncommercial",   "op": "==", "value": true }
    ]}
  ],
  "unmodeled": ["Nachhaltigkeitskonzept erforderlich"] }
```

**The `NEEDS_REVIEW` machinery carries over — and gets cleaner.** The interpreter produces the full
`EligibilityResult`, so both escape hatches survive, with a sharper division of labor than today:
- **`unmodeled_requirements`** — *LLM-authored data*. A requirement with no `Project` field (e.g.
  "Nachhaltigkeitskonzept erforderlich") is written by the formalizer and carried as the `unmodeled`
  list in the DSL object.
- **`missing_fields`** — *interpreter-derived, deterministically*. The interpreter knows which fields
  each predicate reads, so it automatically reports any that are `null` in the incoming `Project`. This
  is **more reliable than today**, where each generated program must remember to hand-write
  `if project.x is None:` guards (a per-program source of error, per approach A's limitation #1); in C
  that logic lives once, in the trusted interpreter.

Either non-empty list forces `NEEDS_REVIEW`, exactly as now — so C keeps A's graceful "don't guess,
defer to a human" behavior without any of the per-program guard boilerplate.

**Why it's the sweet spot** (it resolves the false "code vs. flat filters" dichotomy):
- **Verifiable.** Rules are data — diffable, versionable, one-field-editable, renderable back to German
  next to the source, and validatable against the generated tests above. A wrong rule is a field edit,
  not a regeneration.
- **Expressive where it counts.** `all`/`any`/`not` + prefix/set ops cover the compound and conditional
  rules that flat filters can't, and it keeps the `unmodeled → NEEDS_REVIEW` escape hatch for genuine
  ambiguity — so it loses almost none of A's practical expressiveness.
- **Fast & safe.** Evaluated **in-process in microseconds** by the trusted interpreter — no `exec` of
  LLM code, no Docker pool, no codegen sandbox, no O(N) subprocess. The entire query-time code-execution
  security surface disappears.
- **Funnel-friendly.** The hard-constraint subset (`all` of region/started/non-profit) **compiles to SQL
  or Milvus scalar pre-filters**, shrinking the whole corpus to a few dozen candidates so the full
  evaluation runs only on survivors.
- **Reuses everything.** Same `Project` contract, same extractor, same Milvus retrieval, same
  `EligibilityResult`. The formalizer's NL→structure job (and much of its decomposition prompting)
  transfers; the code-validation + sandbox stack is **deleted** — a net simplification.

**Pitfalls (honest).**
- **DSL design is real work** — scope the operator set deliberately without re-inventing a full rules
  engine.
- **Truly computational rules** (e.g. a funding rate that's a formula of amount and duration) may not
  fit predicates → need a small computed-expression extension or fall back to `NEEDS_REVIEW`. Rare.
- **Still LLM-dependent for translation** — misinterpretation remains possible, but now it's
  inspectable, correctable, and testable (data, not opaque code); net risk far below A.
- **Migration cost** — build the interpreter, re-formalize the corpus into the DSL, rewire search.
  Bounded, and the single well-tested interpreter replaces every per-program LLM-generated function.

**Rough migration sketch.** (1) design the DSL + write/tests the interpreter; (2) change the
formalizer's output target from `code:str` to the DSL object (+ generated tests as the acceptance
gate); (3) evaluate in-process, compiling the hard subset into the retrieval pre-filter; (4) once
eligibility agreement vs. the current code holds on a labeled set, retire `funding_programs.code`, the
runner pool, and the codegen validation pipeline.

---

## Approach B (considered, set aside) — predefined flat filters

A fixed set of typed filter columns (amount range, region, nonprofit flags, deadline, theme…)
extracted per program and queried with indexed SQL/Milvus filters. **Fast and verifiable**, but set
aside in favour of C because: (a) it hits an **expressiveness cliff** — no compound/conditional rules;
(b) it needs a **large normalization backfill** — today amount/region/deadline/applicant-type live only
as raw German NER strings in un-indexed `tags` JSONB or in free-text `description`, so each must be
parsed and normalized (`"bis zu 5.000 €"` → int range, German dates → `date`, region → NUTS, "Verein"
→ enum); and (c) the **long tail gets worse** — an odd rule has nowhere to go, and a new rule kind is a
schema migration rather than a re-run. Note the normalization work in (b) is **not wasted**: it is also
the groundwork for C's hard-constraint pre-filter, so pursuing B's extraction incrementally is a
reasonable first step toward C.

---

## Weighing (▲ strong · ● adequate · ▽ weak)

| Axis | A: Code (current) | B: Flat filters | C: DSL + funnel |
|---|---|---|---|
| Expressiveness / ambiguity | ▲ | ▽ | ● (▲ for the cases that matter) |
| **Verifiability** | ▽ | ▲ | ▲ |
| Scalability / latency | ▽ | ▲ | ▲ |
| Maintainability / debug | ▽ | ▲ | ▲ |
| Failure & safety | ▽ | ▲ | ▲ |
| Fit to what exists today | ▲ (built) | ▽ (big backfill) | ● (reuses contract, deletes sandbox) |

C wins or ties on 5 of 6 axes; it yields to A only on raw expressiveness — an edge that is largely
theoretical here, since the ranker uses eligibility weakly and ambiguity is punted to `NEEDS_REVIEW`
regardless.

## Open questions for a rules-as-data implementation
- **Rule-shape distribution.** A sample of generated `check_eligibility` bodies and classify: pure
  `all`-of-per-field predicates (trivial for B/C) vs. genuine `any`/`not`/cross-field (needs C) vs.
  computational (needs C's escape hatch). That ratio decides how much of C's expressiveness is needed.
- **How eligibility should rank.** Since the ranker demotes only confident-ineligibles, it matters
  whether eligibility is a *filter/annotation* on semantic results (all three can do this; B/C do it
  cheaply as a pre-filter) or a true ranking signal. That choice interacts with which approach pays off.
