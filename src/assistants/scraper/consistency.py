"""Self-correcting output checks for the scraper's terminal answer.

The rescraper enforces its invariants in CODE rather than trusting the model (``apply_rescrape``
downgrades an ``updated`` that would apply nothing, empties a blank description, keeps a
≥1-reachable-reference floor). The scraper had no equivalent: a model could emit ``status: ok``
with a blank description, a blank ``organization``, or ``confidence: high`` on a give-up, and it
would land in the DB as-is. This module is that missing pass — pure, runs in the graph's
``validate`` node after ``url_validation.sanitize``.

Every correction is *downward* (a claim is weakened, never strengthened) and appends a short line
to ``notes``, so the curator always sees that — and why — the agent's own answer was adjusted.
"""

from __future__ import annotations

import re
from typing import List

from src.assistants.scraper.schema import EmitPrograms, ScrapedProgram

# Ranked worst→best; used to cap confidence rather than to compare arbitrary pairs.
_CONFIDENCE_ORDER = ("low", "medium", "high")

# The one heading the writing guidelines make mandatory. Its absence means the model ignored
# the schema, so the text cannot be trusted to be a complete description.
_KURZBESCHREIBUNG_RE = re.compile(r"^##\s+Kurzbeschreibung\s*$", re.MULTILINE)


def _is_gaveup(status: str) -> bool:
    return str(status).startswith("gave-up")


def _cap_confidence(prog: ScrapedProgram, ceiling: str) -> bool:
    """Lower ``confidence`` to ``ceiling`` if it currently claims more. Returns True if changed."""
    try:
        if _CONFIDENCE_ORDER.index(prog.confidence) <= _CONFIDENCE_ORDER.index(ceiling):
            return False
    except ValueError:  # unknown value → normalise it down
        pass
    prog.confidence = ceiling  # type: ignore[assignment]
    return True


def check_program(prog: ScrapedProgram) -> List[str]:
    """Apply the consistency rules to ONE program in place; return the notes that were added."""
    added: List[str] = []
    desc = (prog.description or "").strip()

    # 1. A success status with nothing to serve is not a success. Keep the record (the sources
    #    and the notes are still worth something) but put it in front of a human.
    if not desc and not _is_gaveup(prog.status) and prog.status != "needs_human":
        prog.status = "needs_human"  # type: ignore[assignment]
        added.append("Automatisch auf needs_human gesetzt: Beschreibung leer.")

    # 2. Missing the mandatory heading = the schema was ignored; the text may be a fragment.
    elif desc and prog.status == "ok" and not _KURZBESCHREIBUNG_RE.search(desc):
        prog.status = "partial"  # type: ignore[assignment]
        added.append("Automatisch auf partial gesetzt: Pflichtabschnitt „## Kurzbeschreibung\" fehlt.")

    # 3. Identity fields the DB row needs. `name` feeds uuidv5(url|name), so a blank one would
    #    also collide with every other blank-named program on the same URL.
    if not (prog.name or "").strip():
        prog.name = "(unbekannt)"
        if not _is_gaveup(prog.status):
            prog.status = "needs_human"  # type: ignore[assignment]
        added.append("Automatisch auf needs_human gesetzt: kein Programmname ermittelt.")
    if not (prog.organization or "").strip():
        prog.organization = "(unbekannt)"
        if not _is_gaveup(prog.status) and prog.status != "needs_human":
            prog.status = "needs_human"  # type: ignore[assignment]
        added.append("Automatisch auf needs_human gesetzt: kein Fördergeber ermittelt.")

    # 4. Duplicate references: keep the ranking, drop later repeats (sources[0] stays the main
    #    page). Case- and trailing-slash-insensitive, matching url_validation's normalisation.
    seen = set()
    unique = []
    for s in prog.sources or []:
        key = (s.url or "").strip().rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(s)
    if len(unique) != len(prog.sources or []):
        added.append(f"{len(prog.sources) - len(unique)} doppelte Referenz(en) entfernt.")
        prog.sources = unique

    # 5. Confidence must not outrank the status it accompanies.
    if _is_gaveup(prog.status) or prog.status == "needs_human":
        if _cap_confidence(prog, "low"):
            added.append("Confidence auf low begrenzt (Status ohne verwertbares Ergebnis).")
    elif prog.status == "partial":
        if _cap_confidence(prog, "medium"):
            added.append("Confidence auf medium begrenzt (Status partial).")

    if added:
        prog.notes = (f"{prog.notes or ''} " + " ".join(added)).strip()
    return added


def enforce(emitted: EmitPrograms) -> EmitPrograms:
    """Run the consistency rules over every emitted program, in place."""
    for prog in emitted.programs:
        check_program(prog)
    return emitted


__all__ = ["enforce", "check_program"]
