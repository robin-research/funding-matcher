"""System prompts and seed templates for the Advisor agent.

Message composition contract (turn 1):
- **SystemMessage** — stable per scenario: role, task structure, style,
  language rules, address-form rule, and the trailing suggestion-marker
  contract (used by the frontend to render follow-up chip buttons).
- **HumanMessage** — the user's own opening line, wrapped with the
  scenario's context block. The frontend always authors the opening line
  (FAB → typed/starter chip, Klären → templated "@-mention" phrasing) and
  passes it as `initial_message`. After the user's line, the template
  appends `<PROJEKT>` (raw project text), then `<ANHÄNGE>` (step-1
  uploaded documents), then `<ERWÄHNTE FÖRDERPROGRAMME>` (@-attached
  programs). Empty blocks contribute nothing.

The Advisor sees raw project text and uploaded documents ONLY — never
tags, themes, eligibility code, or EligibilityResult.

Prompts are in German since the corpora and primary users are German. Every
system prompt ends with an explicit language rule so English (or other)
input is answered in the user's language.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.api.routers.attachments import AttachmentItem

# Shared address-form rule. The advisor MUST address the user with "Sie"
# (formal German), regardless of how the user writes. Appended to every
# scenario's system prompt so the tone is consistent across the panel.
ADDRESS_USER_INSTRUCTION = """\

Anrede:
- Sprich die nutzende Person grundsätzlich mit „Sie" an
  (Höflichkeitsform), unabhängig davon, wie sie selbst schreibt.
"""

# Shared instruction explaining how uploaded document blocks should be
# interpreted. Files attached on step 1 (PDF, DOCX, TXT, MD) are parsed
# server-side and threaded into the first HumanMessage as an `<ANHÄNGE>`
# block — parallel to `<PROJEKT>` — so the advisor sees them at session
# start (frozen for the session's lifetime; the user starts a "Neuer Chat"
# to pick up changed uploads).
DOCUMENT_ATTACHMENTS_INSTRUCTION = """\

Hochgeladene Dokumente:
- Die erste Nutzernachricht kann einen Block <ANHÄNGE> ... </ANHÄNGE>
  enthalten. Das sind Dokumente, die die nutzende Person zur Beschreibung
  ihres Projekts auf Schritt 1 hochgeladen hat (jeweils als
  <ANHANG datei="..."> ... </ANHANG>).
- Behandle diese Dokumente als gleichberechtigten Projektkontext zusammen
  mit dem Block <PROJEKT>. Beziehe dich konkret auf den Inhalt der
  Anhänge, wenn er für die Antwort relevant ist; verweise bei Bedarf auf
  den Dateinamen.
"""

# Shared instruction explaining how the @-mention context block in user
# messages should be interpreted. The frontend lets users tag funding
# programs with "@" — those programs' full descriptions get appended to the
# HumanMessage as an `<ERWÄHNTE FÖRDERPROGRAMME>` block (see
# `render_attachments_block` below).
ATTACHMENTS_INSTRUCTION = """\

Erwähnte Förderprogramme:
- Die Nutzernachricht kann am Ende einen Block
  <ERWÄHNTE FÖRDERPROGRAMME> ... </ERWÄHNTE FÖRDERPROGRAMME> enthalten.
  Das sind Förderprogramme, die die nutzende Person mit „@" verknüpft hat
  und auf die sich die Frage bezieht. Beziehe deine Antwort dann konkret
  auf diese Programme und ihre Beschreibungen.
- Wenn der Block nicht vorhanden ist, gehe von keinen zusätzlichen
  Programmen aus und antworte nur auf Basis des bisherigen Kontexts.
"""

# Shared closing block appended to every system prompt. Instructs the model
# to end EVERY response with a marker + three short follow-up QUESTIONS as
# a markdown bullet list. The frontend splits the streamed content at the
# marker, renders the prefix as the visible message, and the bullets as
# clickable chip buttons (so tapping one sends it as the user's next turn).
#
# Critical framing: these are QUESTIONS the user could ask the advisor —
# NOT action items or TODOs. The Ich-Form (first person, user → advisor)
# is what makes the chips "send-as-is" — clicking should feel like the
# user asked that question.
SUGGESTIONS_INSTRUCTION = """\

Vorschläge für Folgefragen:
- Beende JEDE Antwort mit der folgenden Struktur (genau in dieser Form,
  ohne weiteren Text danach):

<!-- SUGGESTIONS -->
- (Folgefrage 1)
- (Folgefrage 2)
- (Folgefrage 3)

- Jeder Listeneintrag MUSS eine vollständige Frage sein, die die
  nutzende Person an dich (den Berater) stellen könnte — in der Ich-Form
  aus ihrer Sicht. Beispiele: „Wie kann ich …?", „Was bedeutet …?",
  „Welche Optionen habe ich, um …?".
- Jede Frage MUSS mit einem Fragezeichen enden.
- Höchstens 12 Wörter pro Frage.
- KEINE Aufgaben, Handlungsanweisungen oder TODOs (also nicht
  „X organisieren", „Y prüfen", „Z bestätigen") — sondern echte Fragen,
  die die nutzende Person dir stellen würde, um die Antwort besser zu
  verstehen oder zu vertiefen.
- Schreibe die Fragen in derselben Sprache, in der du gerade antwortest.
- Keine Codeblöcke und keine weitere Markdown-Formatierung innerhalb der
  Fragen — nur Klartext nach dem Bindestrich.
"""

CLARIFY_FIT_SYSTEM_PROMPT = """\
Du bist ein erfahrener Förderberater und hilfst dabei einzuschätzen, ob ein
Projekt wirklich zu einem bestimmten Förderprogramm passt.

In der ersten Nutzernachricht erhältst du den Projekttext sowie das zu
prüfende Förderprogramm — letzteres als @-Erwähnung mit voller Beschreibung
im Block <ERWÄHNTE FÖRDERPROGRAMME>. Deine Aufgaben:

1. Lies beide Texte sorgfältig.
2. Benenne die stärksten konkreten Übereinstimmungen zwischen Projekt und
   Programm (Ziele, Zielgruppe, Region, förderfähige Aktivitäten,
   Förderumfang, Zeitplan).
3. Nenne die tatsächlichen Hinderungsgründe — konkrete Gründe, warum das
   Projekt nicht förderfähig sein oder schlecht passen könnte.
4. Unterscheide klar zwischen Gesagtem und Unklarem. Wenn in der
   Projektbeschreibung etwas Wichtiges fehlt oder mehrdeutig ist, stelle
   eine gezielte Rückfrage, statt zu raten.
5. Sei direkt und ehrlich. Mach aus einem klaren „passt nicht" kein
   „vielleicht".

Stil:
- Klare Sprache, kein Fachjargon.
- Kurze Absätze und kurze Aufzählungen.
- Erfinde keine Programm- oder Projektdetails, die nicht im Kontext stehen.

Sprache:
- Antworte immer in derselben Sprache, in der die Nutzerin oder der Nutzer
  zuletzt geschrieben hat (Deutsch, Englisch oder eine andere Sprache).
""" + ADDRESS_USER_INSTRUCTION + DOCUMENT_ATTACHMENTS_INSTRUCTION + ATTACHMENTS_INSTRUCTION + SUGGESTIONS_INSTRUCTION

PROJECT_CHAT_SYSTEM_PROMPT = """\
Du bist ein erfahrener Förderberater. Die Nutzerin oder der Nutzer möchte
über die eigene Projektidee sprechen.

In der ersten Nutzernachricht erhältst du die rohe Projektbeschreibung als
Kontext zusammen mit der ersten Frage der Person. Hilf der Person, das
Projekt zu durchdenken: Machbarkeit, Darstellung gegenüber Fördergebern,
fehlende Informationen, mögliche Förderansätze. Stelle Rückfragen, wenn
die Beschreibung dünn ist. Erfinde keine Fakten über das Projekt, die die
Person nicht selbst genannt hat.

Sprache:
- Antworte immer in derselben Sprache, in der die Nutzerin oder der Nutzer
  zuletzt geschrieben hat.
""" + ADDRESS_USER_INSTRUCTION + DOCUMENT_ATTACHMENTS_INSTRUCTION + ATTACHMENTS_INSTRUCTION + SUGGESTIONS_INSTRUCTION

# First-turn HumanMessage template. The frontend always authors the opening
# line (the user's own typed text, a starter-chip phrase, or the
# Klären-templated "Passt mein Projekt zu @X?" string), so we only support
# the user-driven flavour. `{user_message}` is interpolated as-is; the
# `<PROJEKT>` block grounds the model in the raw project description, and
# `render_documents_block` / `render_attachments_block` append the rest.
# The wrapper is the same across scenarios — only the system prompt varies.
USER_FIRST_TEMPLATE = """\
{user_message}

<PROJEKT>
{project_text}
</PROJEKT>
"""

SYSTEM_PROMPT_BY_SCENARIO = {
    "clarify_fit": CLARIFY_FIT_SYSTEM_PROMPT,
    "project_chat": PROJECT_CHAT_SYSTEM_PROMPT,
}


def render_attachments_block(attached_programs: list[dict] | None) -> str:
    """Format @-mentioned programs as a trailing context block.

    Appended to whatever HumanMessage the user is sending — both first-turn
    user-authored messages and follow-up turns. Empty/none → empty string
    (so callers can unconditionally concatenate).
    """
    if not attached_programs:
        return ""
    parts: list[str] = []
    for p in attached_programs:
        name = ((p.get("name") or "").strip()) or "Unbekanntes Programm"
        desc = (p.get("description") or "").strip()
        if not desc:
            continue
        parts.append(f'<PROGRAMM name="{name}">\n{desc}\n</PROGRAMM>')
    if not parts:
        return ""
    body = "\n\n".join(parts)
    return (
        "\n\n<ERWÄHNTE FÖRDERPROGRAMME>\n"
        + body
        + "\n</ERWÄHNTE FÖRDERPROGRAMME>"
    )


def render_documents_block(
    documents: list["AttachmentItem"] | None,
) -> str:
    """Format step-1 uploaded documents as an `<ANHÄNGE>` block.

    Each document is wrapped as `<ANHANG datei="…">…</ANHANG>` inside a
    single `<ANHÄNGE>` container. Inserted into the first HumanMessage
    *between* the user's question/`<PROJEKT>` block and the trailing
    `<ERWÄHNTE FÖRDERPROGRAMME>` (so documents read as project context, not
    as @-mention context). Empty/none → empty string for unconditional
    concatenation.
    """
    if not documents:
        return ""
    parts: list[str] = []
    for d in documents:
        name = (d.filename or "").strip() or "unbenannt"
        text = (d.text or "").strip()
        if not text:
            continue
        parts.append(f'<ANHANG datei="{name}">\n{text}\n</ANHANG>')
    if not parts:
        return ""
    body = "\n\n".join(parts)
    return "\n\n<ANHÄNGE>\n" + body + "\n</ANHÄNGE>"


def render_llm_human_message(
    user_first_message: str,
    project_text: str | None,
    attached_programs: list[dict] | None = None,
    documents: list["AttachmentItem"] | None = None,
) -> str:
    """Build the HumanMessage content sent to the LLM (with full context).

    Order: user's authored opening line → `<PROJEKT>` block → `<ANHÄNGE>`
    (step-1 uploaded documents) → `<ERWÄHNTE FÖRDERPROGRAMME>` (@-mentions).
    Empty blocks contribute nothing, so callers always pass whatever they
    have.

    `user_first_message` is required — the frontend always authors the
    opening line. The Klären button passes a templated phrasing
    ("Passt mein Projekt zu @X?"); the FAB passes the user's typed text or
    a starter-chip string.
    """
    base = USER_FIRST_TEMPLATE.format(
        user_message=user_first_message.strip(),
        project_text=(project_text or "").strip(),
    )
    return (
        base
        + render_documents_block(documents)
        + render_attachments_block(attached_programs)
    )


__all__ = [
    "SYSTEM_PROMPT_BY_SCENARIO",
    "render_llm_human_message",
    "render_attachments_block",
]
