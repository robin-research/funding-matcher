"""Strukturierte Ausgabe des Change-Triage-Agenten (siehe docs/change-triage-agent.md).

Der Agent beurteilt pro **Diff-Hunk** einer veralteten Quelle, ob die Änderung harmlos ist
(→ ignorieren, eine Ignorier-Regel wird angelegt) oder inhaltlich relevant (→ für einen
Menschen liegen lassen). Die Feldbeschreibungen sind bewusst deutsch, da sie modellseitig
gelesen werden und der restliche Prompt deutsch ist."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

_VALID_DECISIONS = frozenset({"keep", "adopt", "ignore"})

# Fallback title per ignore/adopt category, used ONLY when the model omitted `title` (it is meant to
# always set one). Keeps a stored rule/adopt from being nameless in the curator UI („N Zeile(n)
# ignoriert"). Short + sprechend, in the same style as the agent's own titles. Keys == the
# IgnoreCategory literals below.
_CATEGORY_TITLE = {
    "zeitstempel": "Stand-/Datum der Seite",
    "widget": "Live-Widget / Zähler",
    "navigation": "Navigation / Seitenrahmen",
    "nachrichten": "Nachrichten / Teaser",
    "querverweis": "Verweis auf anderes Programm",
    "kosmetik": "Umformulierung",
    "sonstiges": "Sonstiges Beiwerk",
}


def _synth_title(decision: str, category: Optional[str]) -> str:
    """A sensible fallback title when the model omitted one (see HunkVerdict._normalize)."""
    if category and category in _CATEGORY_TITLE:
        return _CATEGORY_TITLE[category]
    return {"ignore": "Wiederkehrende Änderung", "adopt": "Einmalige Änderung"}.get(
        decision, "Zu prüfende Änderung"
    )

# Art des ignorierten Seiten-Beiwerks. Nur bei „ignore“ zu setzen; dient als Badge/Filter im
# Kurator-UI und zur Vertrauensabstufung (ein Zeitstempel ist harmloser als eine Umformulierung).
IgnoreCategory = Literal[
    "zeitstempel",   # Datum/Zeitstempel der Seite selbst („Stand“, „aktualisiert“, „© Jahr“)
    "widget",        # Live-Widget: Wetter, Uhr, Besucher-/Trefferzähler, Kurse/Ticker
    "navigation",    # Navigation & Seitenrahmen: Menüs, Cookie-Banner, Brotkrumen, Sprach-
                     #   umschalter, Suchfeld, Impressum-/Datenschutz-/AGB-Links
    "nachrichten",   # Nachrichten/Teaser/Termine ohne Bezug zu DIESEM Programm
    "querverweis",   # Verweis auf ANDERE Programme / Empfehlungsblöcke
    "kosmetik",      # Umformulierung/Umsortierung/Zeichensetzung ohne Faktenänderung
    "sonstiges",     # sonstiges eindeutig irrelevantes Beiwerk
]


class HunkVerdict(BaseModel):
    index: int = Field(
        ...,
        description=(
            "Die Nummer des Hunks aus dem Attribut nr des Blocks <ÄNDERUNG nr=\"N\">. Muss exakt "
            "diese Nummer sein, damit die Regel dem richtigen Abschnitt zugeordnet wird."
        ),
    )
    decision: Literal["keep", "adopt", "ignore"] = Field(
        ...,
        description=(
            "„keep“ = die Änderung betrifft die BESCHREIBUNG (Betrag, Frist, Zielgruppe, Region, "
            "Zweck, Programmstatus …) ODER ist unklar → einem Menschen vorlegen. "
            "„adopt“ = betrifft die Beschreibung NICHT und ist EINMALIG (kein wiederkehrendes "
            "Muster laut Verlauf) → aktuelle Fassung als neuen Anker übernehmen, keine Regel. "
            "„ignore“ = betrifft die Beschreibung NICHT und WIEDERKEHRT (der Verlauf zeigt an "
            "dieser Stelle wechselnde Werte: Zähler, Datum, Statistik, Wetter …) → dauerhaft per "
            "Regel unterdrücken. Im Zweifel „keep“."
        ),
    )
    category: Optional[IgnoreCategory] = Field(
        None,
        description=(
            "NUR bei „ignore“ und „adopt“ (beides nicht-wesentliches Beiwerk): Art des Beiwerks. "
            "Bei „keep“ das Feld weglassen bzw. null setzen (KEIN leerer String \"\") — eine die "
            "Beschreibung betreffende Änderung ist kein Beiwerk."
        ),
    )
    title: str = Field(
        ...,
        description=(
            "IMMER setzen (bei allen drei Entscheidungen): knapper, sprechender Titel (2–5 Wörter), "
            "der benennt, WORUM es bei der Änderung geht — damit ein Mensch die Art der Änderung auf "
            "einen Blick erkennt. Beispiele: „Trefferzähler der Liste“, „Stand-Datum der Seite“, "
            "„Neue Antragsfrist“, „Förderhöhe geändert“, „Neues Merkblatt verlinkt“."
        ),
    )
    note: str = Field(
        ...,
        description=(
            "Ein Satz fürs Kurator-/Audit-Protokoll — die BEGRÜNDUNG der Entscheidung, bezogen auf "
            "das KONKRET geänderte Element in diesem Hunk (in eigenen Worten, kein wörtliches "
            "Abschreiben der Diff-Zeilen, keine inhaltsleere Floskel; der „title“ nennt das WAS, "
            "die „note“ das WARUM). "
            "„ignore“: welches wiederkehrende Element es ist und woran der Verlauf die Wiederkehr "
            "zeigt. "
            "„adopt“: welches konkrete Element sich änderte und warum es keinen Kernabschnitt der "
            "Beschreibung berührt (nicht nur „einmalige harmlose Änderung“). "
            "„keep“: welche Aussage der Beschreibung betroffen ist bzw. was mit welchem konkreten "
            "Wert ergänzt/geändert werden müsste (z. B. „Förderhöhe 50.000 € → 30.000 €“)."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: object) -> object:
        """Normalise the RAW model output before field validation, so ONE non-compliant field never
        sinks the whole batch (Pydantic validates the entire TriageResult atomically — a single
        invalid verdict discards them all and drops the source to the ``_UNJUDGED_NOTE`` fallback,
        a real bug seen in production). Three guards:

        * ``decision`` — an unknown/typo/cased value → the safe default „keep" (a human then sees it),
          never a validation error.
        * ``category`` — keep only a valid enum value; blank / sentinel („none"/„null"/„leer"/…) /
          unknown → None. On „keep" it is forced None (a description-relevant change is not Beiwerk).
        * ``title`` — the model is told to ALWAYS set one but occasionally drops it; synthesize it
          from the category (or a per-decision label). This is what lets ``title`` be a REQUIRED
          field (better model-compliance signal, no Optional downstream) without ever hard-failing:
          the value is guaranteed present here, before the required-check runs."""
        if not isinstance(data, dict):
            return data
        d = dict(data)

        dec = str(d.get("decision") or "").strip().lower()
        d["decision"] = dec if dec in _VALID_DECISIONS else "keep"

        cat = d.get("category")
        cat = cat.strip().lower() if isinstance(cat, str) else cat
        d["category"] = cat if (cat in _CATEGORY_TITLE and d["decision"] != "keep") else None

        title = d.get("title")
        if not (isinstance(title, str) and title.strip()):
            d["title"] = _synth_title(d["decision"], d["category"])
        return d


class TriageResult(BaseModel):
    verdicts: List[HunkVerdict] = Field(
        ...,
        description=(
            "Genau ein Urteil pro im Prompt gezeigtem Hunk. Keine Nummer auslassen, keine "
            "erfinden."
        ),
    )
