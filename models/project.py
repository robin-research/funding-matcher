"""Canonical Project (eligibility) model with contextual prompt metadata.

This is the shared contract between the extractor (fills it from an applicant's text) and the
formalizer (generates `check_eligibility(project)` code against it). It models ONLY hard eligibility
knockouts — where the project is, whether it has started, whether it's non-commercial, and *who* the
applicant is (a nested/discriminated union). Offer terms (funding amount/rate/duration) are NOT here;
they are soft, user-controlled search facets — see docs/discriminative-search-parameters.md. Design:
docs/eligibility-schema.md.

The base Field.description is neutral; richer, context-specific guidance for LLM prompts lives in
json_schema_extra["contextual_description"][<context>], <context> ∈ {"formalizer", "extractor",
"user"}. The "user" key is shown verbatim in the step-2 form; "formalizer"/"extractor" are injected
into the agents' prompts. All three are German. Nested-model fields carry the same triple and are
surfaced by prompt_schema()'s $defs recursion.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


LegalForm = Literal[
    "eingetragener_verein",         # e.V.
    "stiftung",                     # Stiftung
    "gemeinnuetzige_gesellschaft",  # gGmbH / gUG — gemeinnützig by definition
    "unternehmen",                  # commercial GmbH / AG / …
    "kommune_oeffentlich",          # Kommune / Behörde / öffentliche Einrichtung
    "sonstige",                     # anything else (Schule, Hochschule, Genossenschaft, …)
]


# NB: Applicant is a single FLAT object, NOT a Pydantic discriminated union, on purpose — a union
# renders as oneOf/discriminator, which some function-calling models (Gemini) fill unreliably (see
# docs/eligibility-schema.md). A flat object with an enum `kind` extracts cleanly. (This comment is
# code-only; it must not become a model-visible schema description.)
class Applicant(BaseModel):
    """Antragsteller: `kind` bestimmt den Typ; `age` gilt für eine Person, `legal_form` und
    `is_gemeinnuetzig` für eine Organisation. Alle Felder optional."""

    kind: Optional[Literal["individual", "organization", "informal_initiative"]] = Field(
        default=None,
        description="Applicant type: individual / organization / informal_initiative.",
        json_schema_extra={
            "contextual_description": {
                "formalizer": "Antragstellertyp: 'individual' (Einzelperson), 'organization' (Organisation) oder 'informal_initiative' (nicht eingetragene Initiative). Prüfe `applicant.kind` per Zeichenketten-Vergleich, um zu entscheiden, welche weiteren Felder relevant sind (age bei individual; legal_form/is_gemeinnuetzig bei organization). Passt der geforderte Typ nicht, ist das ein Ausschlussgrund.",
                "extractor": "Bestimme den Antragstellertyp: 'individual' (Einzelperson), 'organization' (Organisation) oder 'informal_initiative' (nicht eingetragene Initiative / lose Gruppe). Wenn unklar, null.",
                "user": "Wer stellt den Antrag?",
            }
        },
    )
    age: Optional[int] = Field(
        default=None,
        description="Age of the applying person in whole years (only meaningful when kind == 'individual').",
        json_schema_extra={
            "contextual_description": {
                "formalizer": "Alter der antragstellenden Person in vollen Jahren — nur relevant bei kind == 'individual'. Numerisches Vergleichsfeld für Altersgrenzen (z. B. Jugendförderung: age < 27).",
                "extractor": "Alter der antragstellenden Person als ganze Zahl, sofern explizit in vollen Jahren angegeben, und nur wenn es sich um eine Einzelperson handelt. Sonst null.",
                "user": "Geben Sie das Alter der antragstellenden Person ein.",
            }
        },
    )
    legal_form: Optional[LegalForm] = Field(
        default=None,
        description="Legal form of the organization (only meaningful when kind == 'organization').",
        json_schema_extra={
            "contextual_description": {
                "formalizer": "Rechtsform der Organisation — nur relevant bei kind == 'organization'. Formuliere Regeln NUR gegen die definierten Werte: 'eingetragener_verein' (e.V.), 'stiftung', 'gemeinnuetzige_gesellschaft' (gGmbH/gUG), 'unternehmen' (gewerblich), 'kommune_oeffentlich' (Kommune/Behörde/öffentliche Einrichtung), 'sonstige'. Verlangt ein Programm eine Rechtsform, die NICHT in dieser Liste steht (z. B. Genossenschaft, Kirchengemeinde), formuliere KEINE Regel darauf, sondern notiere sie in unmodeled_requirements.",
                "extractor": "Nur bei einer Organisation: Ordne die Rechtsform genau einem definierten Wert zu: 'eingetragener_verein' = e. V.; 'gemeinnuetzige_gesellschaft' = gGmbH/gUG; 'unternehmen' = gewerbliche GmbH/AG; 'kommune_oeffentlich' = Kommune/Behörde/öffentliche Einrichtung; 'stiftung'; 'sonstige' für alles andere (z. B. Schule, Kita, Hochschule, Genossenschaft). Wenn unklar, null.",
                "user": "Wählen Sie die Rechtsform Ihrer Organisation.",
            }
        },
    )
    is_gemeinnuetzig: Optional[bool] = Field(
        default=None,
        description="Whether the organization has recognized charitable (gemeinnützig, §52 AO) status (only meaningful when kind == 'organization').",
        json_schema_extra={
            "contextual_description": {
                "formalizer": "Gibt an, ob die Organisation als gemeinnützig anerkannt ist (§52 AO) — nur relevant bei kind == 'organization'. Für Anforderungen wie „nur gemeinnützige Organisationen“ / „Non-Profit“ verwenden. Eine 'gemeinnuetzige_gesellschaft' ist per Definition gemeinnützig (is_gemeinnuetzig == True OR legal_form == 'gemeinnuetzige_gesellschaft').",
                "extractor": "Nur bei einer Organisation: Gibt an, ob sie als gemeinnützig anerkannt ist (offiziell vom Finanzamt). true bei gemeinnützig, false bei gewinnorientiert. Wenn keine Information dazu vorliegt, null.",
                "user": "Ist Ihre Organisation als gemeinnützig anerkannt?",
            }
        },
    )




class Project(BaseModel):
    project_location_nuts: Optional[str] = Field(
        default=None,
        description="EU NUTS hierarchical location code (e.g., 'DE2', 'DE25', 'DE254') of the project.",
        json_schema_extra={
            "contextual_description": {
                "formalizer": "Hierarchischer EU-NUTS-Standortcode (z. B. 'DE2', 'DE25', 'DE254') des Projekts. Für regionale Zugehörigkeit verwende startswith(prefix) (niemals Gleichheit auf Teil-Codes).",
                "extractor": "Leite den tiefst möglichen NUTS-Code ab, der dem angegebenen Projektstandort eindeutig entspricht, unter Nutzung aller verfügbaren Kontextinformationen. Gib den offiziellen Großbuchstaben-Code auf der granularsten sicher bestimmbaren Ebene aus. Setze `quote` auf den Ortsnamen aus dem Text (z. B. „Garching“) und `reasoning` auf einen vollständigen Satz zur Geokodierung (z. B. „„Garching“ wurde via get_nuts_details zu DE21H geokodiert.“) — NICHT nur den Ortsnamen als reasoning.",
                "user": "Geben Sie den Projektstandort ein.",
            }
        },
    )
    project_has_started: Optional[bool] = Field(
        default=None,
        description="Whether the project has already started (work has commenced).",
        json_schema_extra={
            "contextual_description": {
                "formalizer": "Gibt an, ob das Projekt bereits begonnen hat. Viele Programme fördern nur Projekte, die zum Zeitpunkt der Antragstellung NOCH NICHT begonnen haben (kein vorzeitiger Maßnahmenbeginn) — dann ist project_has_started == True ein Ausschlussgrund.",
                "extractor": "Gibt an, ob das Projekt zum Zeitpunkt der Antragstellung bereits begonnen hat. Wenn der Text angibt, dass mit der Arbeit begonnen wurde, true; wenn noch nicht begonnen oder ein Beginn für die Zukunft geplant ist, false. Wenn keine Information dazu, null.",
                "user": "Geben Sie an, ob das Projekt bereits begonnen hat.",
            }
        },
    )
    project_is_noncommercial: Optional[bool] = Field(
        default=None,
        description="Whether the project itself is non-commercial / not-for-profit (regardless of the applicant's status).",
        json_schema_extra={
            "contextual_description": {
                "formalizer": "Gibt an, ob das PROJEKT selbst nicht-kommerziell / nicht auf Gewinn ausgerichtet ist — unabhängig vom Rechts-/Steuerstatus des Antragstellers. Für Anforderungen an die Projektausrichtung („nur nicht-kommerzielle Projekte“) verwenden; NICHT mit applicant.is_gemeinnuetzig (Status der Organisation) verwechseln.",
                "extractor": "Gibt an, ob das Projekt nicht-kommerziell / nicht auf Gewinn ausgerichtet ist. true wenn nicht-kommerziell, false wenn kommerziell/gewinnorientiert. Wenn keine Information dazu, null.",
                "user": "Geben Sie an, ob das Projekt nicht-kommerziell ist.",
            }
        },
    )
    applicant: Optional[Applicant] = Field(
        default=None,
        description="Who is applying (Antragsberechtigung): an object with `kind` + type-specific fields.",
        json_schema_extra={
            "contextual_description": {
                "formalizer": "Der Antragsteller (Antragsberechtigung). Diskriminiert über `kind`: 'individual' (Einzelperson, Feld `age`), 'organization' (Organisation, Felder `legal_form` + `is_gemeinnuetzig`) oder 'informal_initiative' (nicht eingetragene Initiative — ohne Rechtsform/Gemeinnützigkeit). Prüfe IMMER zuerst `applicant.kind` per Zeichenketten-Vergleich (z. B. `applicant.kind == 'organization'`), bevor du typspezifische Felder liest — verwende KEIN isinstance. Passt der geforderte Antragstellertyp nicht (z. B. Programm nur für Vereine, Antragsteller ist Einzelperson), ist das ein Ausschlussgrund.",
                "extractor": "Bestimme zuerst den Antragstellertyp `kind` ('individual' / 'organization' / 'informal_initiative') und fülle dann NUR die zu diesem Typ gehörenden Felder. Wenn nichts zum Antragsteller genannt ist, null.",
                "user": "Wer stellt den Antrag?",
            }
        },
    )


__all__ = ["Project", "Applicant", "LegalForm"]
