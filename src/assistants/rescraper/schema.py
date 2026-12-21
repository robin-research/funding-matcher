"""Structured output schema for the rescraper assistant (see docs/rescraper.md).

The rescraper EDITS an existing program description when the change-triage agent kept a source
change as meaningful. Its logical output is one program-level decision:

* ``updated``          — a new description (the curated text with the change folded in).
* ``no_change_needed`` — the change does not affect the description (triage safety-net); accept the
  new source state, but write nothing.
* ``needs_human``      — it cannot safely decide; leave the program flagged and say why in ``notes``.

An LLM can't return a Python object, so it calls the terminal ``EmitRescrape`` tool; the graph
intercepts the call and validates the args against this schema.

The validators are deliberately self-correcting (a lesson from the change-triage agent, where one
stray field sank the whole result): an empty ``description`` string becomes ``None``, and an
``updated`` verdict with no description is downgraded to ``needs_human`` rather than producing a
broken "update" with no text.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from src.assistants.scraper.schema import SourceRef  # reuse the scraper's reference schema

RescrapeOutcome = Literal["updated", "no_change_needed", "needs_human"]


class ReplaceSource(BaseModel):
    """Replace an existing reference's URL (e.g. a dead one → its working new location). The old
    reference is soft-deleted and the new one added, so it stays fully revertible."""

    old_url: str = Field(..., description="Die aktuelle (zu ersetzende) Referenz-URL, exakt wie in <QUELLEN>.")
    new: SourceRef = Field(..., description="Die neue Referenz ({title, url, type}) — du musst sie in diesem Lauf erfolgreich abgerufen haben.")

_DOWNGRADE_NOTE = (
    "(Automatisch auf needs_human gesetzt: outcome war „updated“, aber weder Beschreibung noch "
    "Referenzänderung geliefert.)"
)

# Fallback title per outcome, used ONLY when the model omitted `title` (it is meant to always set
# one). Shown in the „Beschreibungs-Verlauf" next to the note.
_OUTCOME_TITLE = {
    "updated": "Beschreibung aktualisiert",
    "no_change_needed": "Keine Beschreibungsänderung",
    "needs_human": "Manuelle Prüfung nötig",
}
_VALID_OUTCOMES = frozenset(_OUTCOME_TITLE)


class EmitRescrape(BaseModel):
    """Abschluss-Tool: liefere die Entscheidung, wie die Beschreibung zu aktualisieren ist.

    Rufe dies GENAU EINMAL am Ende auf. Genau EIN ``outcome`` fürs ganze Programm (alle Quellen und
    alle Änderungen zusammen)."""

    outcome: RescrapeOutcome = Field(
        ...,
        description=(
            "„updated“ = die Änderung betrifft die Beschreibung; gib in „description“ die "
            "vollständige, aktualisierte Beschreibung zurück (bestehende Fassung, minimal angepasst). "
            "„no_change_needed“ = die Änderung berührt die Beschreibung NICHT (z. B. reines "
            "Seiten-Beiwerk, das die Triage übersehen hat); es wird nichts geschrieben, der neue "
            "Quellstand aber akzeptiert. „needs_human“ = du kannst es nicht sicher entscheiden "
            "(mehrdeutig, Programm-Status/Lebenszyklus, eine benötigte Referenz nicht lesbar); "
            "erkläre in „notes“ warum. Im Zweifel „needs_human“."
        ),
    )
    description: Optional[str] = Field(
        None,
        description=(
            "NUR bei „updated“: die vollständige aktualisierte Programmbeschreibung als deutscher "
            "Markdown nach dem festen Überschriften-Schema (identisch zum Erstell-Agenten). Ändere "
            "so wenig wie möglich — übernimm die bestehende Fassung Wort für Wort und passe nur die "
            "Stellen an, die die Änderung erfordert. Bei „no_change_needed“/„needs_human“ leer lassen."
        ),
    )
    title: str = Field(
        ...,
        description=(
            "Knapper, sprechender Titel (2–5 Wörter), der die Änderung benennt — wird im "
            "„Beschreibungs-Verlauf“ neben der Notiz angezeigt. Beispiele: „Neue Antragsfrist "
            "ergänzt“, „Förderhöhe aktualisiert“, „Programm ausgelaufen“. IMMER setzen."
        ),
    )
    notes: str = Field(
        ...,
        description=(
            "Ein Satz fürs Kurator-/Audit-Protokoll: bei „updated“ WAS du geändert hast und WARUM "
            "(Beschreibung UND/ODER Referenzen); bei „no_change_needed“ WARUM die Änderung die "
            "Beschreibung nicht berührt; bei „needs_human“ WARUM du es einem Menschen überlässt."
        ),
    )
    add_sources: List[SourceRef] = Field(
        default_factory=list,
        description=(
            "Neue Referenzen ({title, url, type}), die du in diesem Lauf ERFOLGREICH abgerufen hast "
            "und die förderrelevant sind (z. B. eine neu verlinkte Förderrichtlinie/Merkblatt als PDF, "
            "eine neue relevante Unterseite). Dieselben Regeln wie beim Erstell-Agenten. Erfinde KEINE "
            "URLs. Leer lassen, wenn keine neue Referenz hinzukommt."
        ),
    )
    replace_sources: List[ReplaceSource] = Field(
        default_factory=list,
        description=(
            "Ersetze eine bestehende Referenz durch ihre neue, funktionierende URL — vor allem, wenn "
            "eine Quelle dauerhaft nicht erreichbar ist und du ihre neue Adresse über einen Link auf "
            "einer erreichbaren Seite gefunden und abgerufen hast. Leer lassen, sonst."
        ),
    )
    remove_sources: List[str] = Field(
        default_factory=list,
        description=(
            "URLs zu entfernender Referenzen — NUR für echte Duplikate oder eindeutig off-topic "
            "gewordene Quellen. Entferne KEINE nur vorübergehend offline Quelle (die kommt evtl. "
            "zurück) und lass mindestens EINE erreichbare Referenz übrig. Leer lassen, sonst."
        ),
    )

    def touches_sources(self) -> bool:
        return bool(self.add_sources or self.replace_sources or self.remove_sources)

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: object) -> object:
        """Normalise raw output before field validation: an unknown `outcome` → the safe default
        „needs_human"; a missing/blank `title` → a per-outcome fallback (so `title` can be REQUIRED
        without hard-failing when the model drops it); source-delta lists coerced to lists."""
        if not isinstance(data, dict):
            return data
        d = dict(data)
        oc = str(d.get("outcome") or "").strip().lower()
        d["outcome"] = oc if oc in _VALID_OUTCOMES else "needs_human"
        title = d.get("title")
        if not (isinstance(title, str) and title.strip()):
            d["title"] = _OUTCOME_TITLE[d["outcome"]]
        for k in ("add_sources", "replace_sources", "remove_sources"):
            if d.get(k) is None:
                d[k] = []
        return d

    @field_validator("description", mode="before")
    @classmethod
    def _blank_description_to_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @model_validator(mode="after")
    def _reconcile_outcome_and_description(self) -> "EmitRescrape":
        if self.outcome == "updated" and self.description is None and not self.touches_sources():
            # An „updated“ that changes NOTHING (no text, no references) is unusable — downgrade.
            object.__setattr__(self, "outcome", "needs_human")
            object.__setattr__(self, "title", _OUTCOME_TITLE["needs_human"])
            object.__setattr__(self, "notes", f"{self.notes} {_DOWNGRADE_NOTE}".strip())
        elif self.outcome != "updated":
            # A no-op outcome never carries edits — drop them so apply can't misfire.
            if self.description is not None:
                object.__setattr__(self, "description", None)
            object.__setattr__(self, "add_sources", [])
            object.__setattr__(self, "replace_sources", [])
            object.__setattr__(self, "remove_sources", [])
        return self


__all__ = ["EmitRescrape", "ReplaceSource", "RescrapeOutcome"]
