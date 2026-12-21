# Eligibility schema

This documents the eligibility *contract* (`Project` in `models/project.py`) — the fields
the extractor fills from an applicant and the formalizer's generated code checks against. It sticks
with the current **code-generation** mechanism (see `eligibility-representation.md` for the mechanism
options; this doc is only about *what* is modeled, not *how* the rule is evaluated). The
"Where it lives in the code" section lists the relevant files.

## Purpose & the one principle

The schema exists to **filter out programs an applicant is genuinely *not eligible* for** — hard
knockouts only. Whether a variable belongs is decided by a single test:

> **Requirement vs. offer term.** A *requirement* (Voraussetzung/Antragsberechtigung) is a condition
> the applicant must satisfy — mismatch ⇒ *ineligible* (a knockout). An *offer term*
> (Förderkondition — amount, rate, duration) describes what the program provides — mismatch is *not*
> disqualifying (the applicant can top up elsewhere). **Requirements go in the schema; offer terms do
> not.**

This is validated by the BMWK **Förderdatenbank** (~2,500 programs), whose entire filter set is four
*categorical* facets — *who may apply · region · topic · instrument* — with **no numeric filters at
all** (no amount, duration, or deadline). We adopt the "who" and "where" as hard gates, route "topic"
to semantic retrieval, and drop "instrument".

## The schema

Top-level model `Project`. Every
field is `Optional`; **null = "not stated"**, which the generated code turns into `missing_fields` →
`NEEDS_REVIEW` (never a wrongful exclusion). Each field keeps the existing per-context prompt strings
(`json_schema_extra["contextual_description"]` = {formalizer, extractor, user}).

```python
# ── top level: project-scoped hard gates + the applicant ──────────────
class Project(BaseModel):
    project_location_nuts    : Optional[str]        # hard — deepest EU NUTS code; matched by startswith
    project_has_started      : Optional[bool]       # hard — kein vorzeitiger Maßnahmenbeginn
    project_is_noncommercial : Optional[bool]       # hard — the PROJECT itself is non-commercial/nonprofit
    applicant                : Optional["Applicant"] # hard — Antragsberechtigung (flat object)

# ── applicant: a FLAT object keyed by `kind` (NOT a discriminated union — see note below) ──
class Applicant(BaseModel):
    kind             : Optional[Literal["individual", "organization", "informal_initiative"]]
    age              : Optional[int]                 # only meaningful when kind == individual
    legal_form       : Optional["LegalForm"]         # only meaningful when kind == organization
    is_gemeinnuetzig : Optional[bool]                # §52 AO status — only meaningful when kind == organization

LegalForm = Literal[
    "eingetragener_verein",         # e.V.
    "stiftung",                     # Stiftung
    "gemeinnuetzige_gesellschaft",  # gGmbH / gUG — implies is_gemeinnuetzig == True
    "unternehmen",                  # commercial GmbH / AG / …
    "kommune_oeffentlich",          # Kommune / Behörde / öffentliche Einrichtung
    "sonstige",                     # anything else (Bildungseinrichtung, Hochschule, Genossenschaft, …)
]
```

### Design notes
- **Flat object, NOT a discriminated union — on purpose.** `kind` selects the type; `age`,
  `legal_form`, `is_gemeinnuetzig` are relevant per `kind` (guarded in code). A `Union[Individual, Organization, InformalInitiative]` with a `discriminator` would
  render as `oneOf` + `discriminator` in the function-calling tool schema, which **Gemini fills
  unreliably** (it can return the bare tag `"organization"` instead of the object). A flat object with an
  enum `kind` extracts cleanly and also makes the generated code crash-proof — `a.age` on an
  organization is simply `None`, never an `AttributeError`. The cost is only a modeling nicety
  (per-type field presence is a runtime convention, not a compile-time constraint).
- **`legal_form` and `is_gemeinnuetzig` are distinct gates.** "nur e.V." (form) ≠ "nur gemeinnützig"
  (tax status); an e.V. may or may not be gemeinnützig, a `gemeinnuetzige_gesellschaft` always is.
- **`is_gemeinnuetzig` (applicant status) vs. `project_is_noncommercial` (project nature)** are also
  distinct: a commercial company can run a non-commercial community project, and programs sometimes
  require the *project* to be non-commercial regardless of the applicant. Both gates are common in
  civic funding.
- **`sonstige` is a catch-all, not a rejectable value.** See the formalizer rules below.

### Deliberately excluded — and where each lives instead
| Not in the schema | Handled by |
|---|---|
| funding amount / rate / duration | offer terms, never a knockout (soft filters: see `discriminative-search-parameters.md`, not implemented) |
| submission date / deadline | dropped (often unknown pre-project); if wanted, a soft "window open now?" facet off the system clock |
| topic / theme / target group | **semantic retrieval + the 17-label theme taxonomy** |
| funding instrument (Förderart) | out of scope for this corpus (grant-dominated) |

## How it works end to end

**Ingest (once per program):** `description` → **formalizer** → `check_eligibility(project_data) ->
EligibilityResult`, stored in `funding_programs.code`. The program's own regions/forms/thresholds are
baked into that code.

**Query:** applicant text → **extractor** → `Project` (or the step-2 form fills it) →
Milvus semantic retrieve → run each candidate's code on the project → `EligibilityResult` →
`BucketedRanker` demotes confident-ineligibles.

**Result shape** (`models/eligibility.py`): `status ∈ {ELIGIBLE, INELIGIBLE,
NEEDS_REVIEW}` with `violations` / `successes` / `missing_fields` / `unmodeled_requirements`. Status:
any hard violation → `INELIGIBLE`; else any missing/unmodeled → `NEEDS_REVIEW`; else `ELIGIBLE`.

**Location matching.** The applicant resolves to the *deepest* NUTS (`DE212` = München-Stadt); the
program's code holds its allowed *prefix* (`DE2` Bayern, or a Kreis-level prefix for a very local
program); `startswith` matches down to Landkreis grain. Fine NUTS is therefore *not* false precision —
a local program gates exactly, a Bundesland program still matches everyone inside it, and a program
with no geographic restriction simply emits no location check.

**Worked example** — program: *"Nur gemeinnützige eingetragene Vereine; Projekt in Bayern; darf noch
nicht begonnen haben."*

```python
def check_eligibility(project_data: Project) -> EligibilityResult:
    v, s, missing, unmodeled = [], [], [], []
    a = project_data.applicant
    if a is None:
        missing.append("Angaben zum Antragsteller fehlen.")
    elif a.kind != "organization":                       # individual / informal → knockout
        v.append("Nur eingetragene Vereine sind antragsberechtigt.")
    else:
        if a.legal_form == "eingetragener_verein": s.append("Eingetragener Verein.")
        elif a.legal_form == "sonstige" or a.legal_form is None:
            missing.append("Rechtsform unklar — Prüfung nötig.")   # don't hard-reject an ambiguous form
        else: v.append("Nur eingetragene Vereine sind antragsberechtigt.")
        if a.is_gemeinnuetzig is True or a.legal_form == "gemeinnuetzige_gesellschaft":
            s.append("Gemeinnützigkeit bestätigt.")
        elif a.is_gemeinnuetzig is False: v.append("Nur gemeinnützige Organisationen.")
        else: missing.append("Angabe zur Gemeinnützigkeit fehlt.")

    loc = project_data.project_location_nuts
    if loc is None: missing.append("Projektstandort fehlt.")
    elif loc.startswith("DE2"): s.append("Projekt liegt in Bayern.")
    else: v.append("Projekt muss in Bayern liegen.")

    if project_data.project_has_started is True:
        v.append("Das Projekt darf noch nicht begonnen haben.")
    # ... status derivation ...
```

A gemeinnütziger e.V. in München, not started → **ELIGIBLE**. An individual applicant (`kind == "individual"`) → the
`kind != organization` knockout → **INELIGIBLE**. A missing gemeinnützig flag → **NEEDS_REVIEW**, not
a wrongful exclusion.

## Formalizer rules (prompt guidance)

These are the disciplines the formalizer prompt must encode so the generated code uses the schema
correctly.

**1. Guard on `kind` before applying a type-specific rule.** All applicant fields always exist (flat
object), so reading `a.age` on an organization is `None`, not a crash — but a rule should still check
`a.kind == "organization"` first so it doesn't apply an org rule to a person (and vice-versa). Narrow
via **`.kind` string comparison**, *not* `isinstance`/`getattr`.

**2. Only write rules against *defined* enum values.** If a program requires a legal form that is not
in `LegalForm` (e.g. Genossenschaft, Kirchengemeinde, Berufsverband), **do not invent a comparison** —
append a sentence to `unmodeled_requirements` instead. `sonstige` on the *applicant* side, when a
program requires a specific named form, is treated as `missing_fields`/`NEEDS_REVIEW` (an ambiguous
form we cannot confirm mismatches), never a hard violation.

**3. Map natural-language wording to schema predicates.** The prompt carries an explicit table:

| Program wording (German) | Schema predicate |
|---|---|
| "nur gemeinnützige Organisationen" / "Non-Profit-Organisationen" | `applicant.kind == "organization" and applicant.is_gemeinnuetzig == True` |
| "nur eingetragene Vereine" / "e. V." | `applicant.legal_form == "eingetragener_verein"` |
| "Stiftungen" | `applicant.legal_form == "stiftung"` |
| "gemeinnützige GmbH / gGmbH / gUG" | `applicant.legal_form == "gemeinnuetzige_gesellschaft"` |
| "Kommunen / Gemeinden / öffentliche Einrichtungen" | `applicant.legal_form == "kommune_oeffentlich"` |
| "Unternehmen / gewerblich" | `applicant.legal_form == "unternehmen"` |
| "nur Privatpersonen / Einzelpersonen" | `applicant.kind == "individual"` |
| "auch nicht eingetragene Initiativen / lose Gruppen" | allow `applicant.kind == "informal_initiative"` |
| "das Projekt muss gemeinnützig / nicht-kommerziell sein" | `project_data.project_is_noncommercial == True` |
| a form NOT in the enum (Genossenschaft, Kirchengemeinde, …) | → `unmodeled_requirements` (no invented value) |

Note the applicant-status vs. project-nature split: "gemeinnützige *Organisation*" → `is_gemeinnuetzig`
(the applicant), while "gemeinnütziges/nicht-kommerzielles *Projekt*" → `project_is_noncommercial`
(the project). Some programs require both.

**4. Be false-negative-averse (only hard-reject a clear knockout).** Wrongly *hiding* a program the
applicant could win is the expensive error. Emit a `violation` only when the program *clearly*
excludes the applicant; anything soft, negotiable, or ambiguous → `unmodeled_requirements` /
`missing_fields`, so it surfaces as `NEEDS_REVIEW` and stays visible, ranked by semantic relevance.

## Extractor and step-2 form

- The **extractor** determines `kind` first, then fills the applicant's other fields; the geolocation
  tool resolves `project_location_nuts`; tri-state booleans keep the null = "not stated" discipline.
  The `value/quote/reasoning` wrapper (`models/model_render/extracted_project.py`) recurses into
  the `applicant` sub-model, so each applicant field carries its own quote and reasoning.
- The **step-2 form** is conditional: the user picks the applicant type and then sees only that
  type's fields (age, or legal form + gemeinnützig).

## Where it lives in the code
- `models/project.py`: `Project`, `Applicant` (flat, keyed by `kind`) and `LegalForm`.
- `src/assistants/formalizer/prompts.py`: the four rules above (kind-guard, defined-values-only,
  NL→predicate table, false-negative bias) and the `<BEISPIEL>` worked examples.
- `src/validation/fixtures.py`: sandbox fixtures covering each applicant kind (an individual,
  organizations with different legal forms, an informal initiative) and projects without applicant
  data, so a missing guard fails validation.
- `models/model_render/extracted_project.py`: the metadata wrapper, including nested models.
- `src/assistants/extractor/prompts.py`: kind-first extraction guidance.
- Step-2 form: `web-ui/src/components/ProjectInput.tsx`, driven by `GET /project/schema` and the
  field descriptions.

## Not in scope here
Soft/offer-term filtering (amount/rate/duration sliders on program metadata) + its pitfalls →
`discriminative-search-parameters.md`; the rules-as-data alternative → `eligibility-representation.md`.
