"""Structured output schema for the scraper assistant.

The agent's logical output is ``list[ScrapedProgram]`` — one program normally, or
several when a single source page splits into independently-applicable funding
offers (the split rule in the system prompt). An LLM can't return a Python object, so it delivers that list
by calling the terminal ``EmitPrograms`` tool; the graph intercepts the call,
validates the args against this schema, and treats them as the final answer.

Mapping to the ``funding_programs`` table at promotion time:
    name           -> funding_programs.name
    organization   -> funding_programs.organization
    sources[0].url -> funding_programs.url          (the ranked main entry point)
    description    -> funding_programs.description   (the markdown body)
    group_id       -> funding_programs.group_id
    status, confidence, sources, notes -> source_meta JSONB

There is a SINGLE URL list — ``sources`` — that is at once the provenance, the ranked
human entry points, and the freshness Referenzen (``sources[0]`` = the main page). The
input seed links are NOT an agent field: the worker stores the authoritative
``provided_urls`` from the job into source_meta, so the agent never echoes them.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

# Status values match the system prompt. `ok` / `partial` are successes; `needs_human` is the
# rescraper's escalation vocabulary ported over — content WAS found but can't be attributed or
# judged safely, so it is kept and put in front of a curator rather than guessed at or thrown
# away; the `gave-up:*` variants record why no usable content was produced at all. Every
# variant still produces a row, so nothing is silently lost.
ProgramStatus = Literal[
    "ok",
    "partial",
    "needs_human",
    "gave-up:login-required",
    "gave-up:blocked",
    "gave-up:dead-link",
    "gave-up:no-content",
]

Confidence = Literal["high", "medium", "low"]


class SourceRef(BaseModel):
    """Eine Referenzseite oder -PDF eines Programms.

    Eine Quelle ist eine Seite, die du ERFOLGREICH abgerufen hast und die sinnvolle
    Förderinformationen enthielt; sie dient zugleich als menschlicher Einstiegspunkt.
    Die ``sources``-Liste ist nach Relevanz GEORDNET: ``sources[0]`` = die Hauptseite
    des Programms (Übersichtsseite, niemals ein reines Antrags-/Login-Portal), danach
    Förderrichtlinien, FAQ/Flyer und bindende PDFs.
    """

    title: str = Field(
        ..., description="Kurze menschenlesbare Bezeichnung, z. B. 'Programmseite', 'Förderrichtlinie', 'FAQ'."
    )
    url: str = Field(..., description="Absolute http(s)-URL, die erfolgreich abgerufen wurde.")
    type: Literal["html", "pdf"] = Field(..., description="Dokumentart: 'html' oder 'pdf'.")


class ScrapedProgram(BaseModel):
    """Ein eigenständig beantragbares Förderangebot, verfasst aus seinen ``sources``.

    Die Ausgabeeinheit ist ein Förderprogramm/eine Förderlinie, NICHT eine URL. Aus
    einer Quellseite entstehen mehrere nur bei einem echten Split (siehe Aufteilungsregel).
    """

    name: str = Field(
        ...,
        description="Titel des Programms/der Förderlinie (Deutsch). Auch bei Aufgabe "
        "eine beste Schätzung, damit der Datensatz identifizierbar bleibt.",
    )
    organization: str = Field(
        ...,
        description="Name des Fördergebers/der Organisation. PFLICHT, nicht leer.",
    )
    description: str = Field(
        ...,
        description="Der Markdown-BODY des Programms auf Deutsch — das Überschriften-"
        "Schema, nur Überschriften mit Inhalt. Dies ist der durchsuchbare Text für "
        "Indexierung und Verschlagwortung. Keine YAML-Frontmatter; der Programmname "
        "gehört NICHT als Titel hinein. Darf nur bei einem gave-up-Status leer sein.",
    )
    sources: List[SourceRef] = Field(
        ...,
        min_length=1,
        description="GEORDNETE Liste der Referenzseiten/-PDFs, die du erfolgreich "
        "abgerufen hast und die sinnvolle Informationen enthielten. sources[0] = die "
        "Hauptseite des Programms (menschlicher Einstiegspunkt). Mindestens ein "
        "Eintrag — bei Aufgabe die einzige relevanteste versuchte URL, damit der "
        "Datensatz eine URL und Identität behält. Nimm niemals Seiten auf, die nichts "
        "beitrugen (Impressum, off-topic PDFs, fehlgeschlagene Abrufe).",
    )
    status: ProgramStatus = Field(
        ...,
        description="ok | partial | needs_human | gave-up:<grund>. `needs_human`: du hast "
        "etwas gefunden, kannst es aber nicht sicher zuordnen oder bewerten (reparierte Seite "
        "gehört evtl. zu einem anderen Programm, Programm wirkt ausgelaufen, widersprüchliche "
        "Quellen) — im Zweifel lieber das als eine geratene Beschreibung. Begründung in `notes`.",
    )
    confidence: Confidence = Field(
        ...,
        description="Selbsteinschätzung der Vollständigkeit/Verlässlichkeit dieser "
        "Extraktion (high | medium | low).",
    )
    notes: str = Field(
        ...,
        description="PFLICHT — Prozess-Protokoll FÜR DEN KURATOR (Reviewer), auf "
        "Deutsch: welche Seiten/PDFs du warum genutzt und welche du verworfen hast, "
        "Stolpersteine (fehlerhafte Seed-Links, 404/Weiterleitungen, Blockaden, "
        "unsichere Split-Entscheidung), fehlende Kernfakten und — bei Aufgabe — warum. "
        "Sachlich, keine Marketingtexte; nur, was der Reviewer zur Beurteilung braucht.",
    )
    group_id: Optional[str] = Field(
        default=None,
        description="Gemeinsamer Slug über Geschwister aus einer aufgeteilten Quelle; "
        "null bei einem einzelnen Programm.",
    )


class EmitPrograms(BaseModel):
    """Abschluss-Tool: liefere das fertige Ergebnis.

    Rufe dies GENAU EINMAL nach Abschluss der Recherche auf, mit allen an den
    übergebenen URLs gefundenen Förderprogrammen — normalerweise eines, mehrere nur
    bei einer aufgeteilten Quellseite.
    """

    programs: List[ScrapedProgram] = Field(
        ...,
        description="Alle aus den übergebenen URLs extrahierten Förderprogramme (>=1).",
    )


__all__ = [
    "SourceRef",
    "ScrapedProgram",
    "EmitPrograms",
    "ProgramStatus",
    "Confidence",
]
