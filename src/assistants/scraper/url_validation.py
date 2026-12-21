"""Post-emit URL reliability check for the scraper agent.

The reasoning model occasionally *mutates* a reference URL — it fetched
``https://foerderer.example.de/foerderungen`` but emits a plausible-but-wrong variant like
``https://foerderer.example.de/de/foerderungen/`` that 404s. Those hallucinated URLs would
otherwise become permanently-„Offline" freshness Referenzen downstream.

Defence in two cheap layers, both here (pure, network-injected):

1. **Constrain (free).** Every reference URL the agent emits is normalise-matched
   against the set it *successfully fetched* during the run (``fetched_ok`` —
   reconstructed from the tool conversation, excluding failed/empty/refused fetches).
   A match is trusted with no network call. A mutated URL won't match → step 2.
2. **Validate (network, only the unmatched).** Probe the leftovers with the freshness
   layer's robust ``fetch_fingerprint`` (SSL-fallback + browser impersonation, so a
   URL that merely 403s is NOT falsely declared dead — it costs no SGAI credits).
   Only a hard **HTTP 404/410** counts as dead; blocks/timeouts get the benefit of the
   doubt (kept), because those are exactly the cases the agent couldn't verify either.

The graph then does one bounded repair round (hand the dead URLs back to the model)
and, as a backstop, ``sanitize`` drops any still-dead reference. We never
auto-*substitute* a guessed URL — dead ones are dropped or the agent replaces them.
"""

from __future__ import annotations

import re
from typing import Callable, Dict, Iterable, List, Optional, Set
from urllib.parse import urlsplit, urlunsplit

from src.assistants.scraper.schema import EmitPrograms, ScrapedProgram, SourceRef

# Fetch tools whose successful results seed the trusted set (mirror _FETCH_COST).
_FETCH_TOOLS = ("scrape_page", "extract_page")
# Result prefixes that mean the fetch did NOT return real content — a URL behind one
# of these is unverified, so it must not count as "successfully fetched".
_FAILURE_PREFIXES = ("SCRAPE_FAILED", "SCRAPE_EMPTY", "EXTRACT_FAILED", "FETCH_BUDGET", "Unknown tool")
_FAILURE_RE = re.compile(r"^(scrape_page|extract_page) failed:")

# A probe verdict is one of these. Only "dead" is actioned; "unknown" (blocks,
# timeouts, connection errors) is kept — punishing it risks dropping a real URL.
Verdict = str  # "ok" | "dead" | "unknown"

# HTTP statuses that unambiguously mean "this URL does not exist / is gone".
_DEAD_STATUSES = frozenset({404, 410})


def _norm_url(url: str) -> str:
    """Normalise for matching: lowercase scheme+host, drop trailing slash + fragment.

    Deliberately conservative — we do NOT strip ``www`` or the query. Over-matching
    could trust a hallucination that coincidentally normalises onto a fetched URL;
    under-matching only costs a cheap probe. When unsure, let it be probed.
    """
    if not url:
        return ""
    try:
        s = urlsplit(url.strip())
    except ValueError:
        return url.strip().lower()
    scheme = (s.scheme or "https").lower()
    host = (s.hostname or "").lower()
    path = s.path.rstrip("/")
    return urlunsplit((scheme, host, path, s.query, ""))


def _is_pdf_url(url: str) -> bool:
    return url.lower().split("?", 1)[0].rstrip("/").endswith(".pdf")


def fetched_ok_urls(messages: Iterable) -> Set[str]:
    """URLs whose fetch tool call returned real content, from the tool conversation.

    A fetch that failed / came back empty / was refused over budget carries a marker
    prefix on its ToolMessage — those URLs are excluded, so a failed fetch never
    counts as verification (the caller must have *successfully* read the page).
    """
    id_to_url: Dict[str, str] = {}
    for m in messages or []:
        for tc in getattr(m, "tool_calls", None) or []:
            if tc.get("name") in _FETCH_TOOLS and tc.get("id"):
                url = (tc.get("args") or {}).get("url")
                if url:
                    id_to_url[tc["id"]] = url
    ok: Set[str] = set()
    for m in messages or []:
        cid = getattr(m, "tool_call_id", None)
        if cid not in id_to_url:
            continue
        content = getattr(m, "content", None)
        if not isinstance(content, str) or not content.strip():
            continue
        if content.startswith(_FAILURE_PREFIXES) or _FAILURE_RE.match(content):
            continue
        ok.add(id_to_url[cid])
    return ok


def verdict_from_fingerprint(fp: Dict) -> Verdict:
    """Map a freshness ``fetch_fingerprint`` result to a reliability verdict.

    Reachable content (html/pdf) → ok. A hard 404/410 → dead. Everything else —
    blocks (401/403/429/451, already routed to ``unverifiable`` upstream), JS-only
    pages, timeouts, connection errors — is ``unknown`` and kept.
    """
    kind = fp.get("kind")
    if kind in ("html", "pdf"):
        return "ok"
    if kind == "unreachable":
        m = re.search(r"HTTP (\d+)", str(fp.get("reason") or ""))
        if m and int(m.group(1)) in _DEAD_STATUSES:
            return "dead"
    return "unknown"


def _is_gaveup(prog: ScrapedProgram) -> bool:
    return str(prog.status).startswith("gave-up")


def program_ref_urls(prog: ScrapedProgram) -> List[str]:
    """Ordered, de-duplicated reference URLs of one program — its ``sources`` list
    (``sources[0]`` is the main page)."""
    out: List[str] = []
    seen: Set[str] = set()
    for s in prog.sources or []:
        if not s.url:
            continue
        n = _norm_url(s.url)
        if n not in seen:
            seen.add(n)
            out.append(s.url)
    return out


def dead_refs(
    programs: List[ScrapedProgram],
    probe: Callable[[str], Verdict],
) -> List[str]:
    """Reference URLs that probe as dead (HTTP 404/410). Each distinct URL once.

    Every reference URL is probed — we deliberately do NOT exempt URLs the agent
    "fetched". SGAI is a headless browser: on a hard 404 it often still renders the
    site's 404/redirect shell and returns content, so a fetch success is NOT proof
    the URL itself resolves (the exact soft-404 case where a broken *seed* URL gets
    echoed as the main source). A block/timeout probes as ``unknown`` and is kept, so
    probing a valid-but-bot-blocked page can never wrongly drop it.

    Give-up programs are skipped: their source is an honest record of a URL that
    failed, so a dead link there is expected — sanitizing it away would leave the
    not-null ``url`` column with nothing.
    """
    dead: List[str] = []
    seen: Set[str] = set()
    for prog in programs:
        if _is_gaveup(prog):
            continue
        for url in program_ref_urls(prog):
            n = _norm_url(url)
            if n in seen:
                continue
            seen.add(n)
            if probe(url) == "dead":
                dead.append(url)
    return dead


def partition_fetched(fetched_ok: Set[str], dead_urls: List[str]) -> Set[str]:
    """``fetched_ok`` minus anything flagged dead — so a soft-404 URL that SGAI
    'fetched' is never shown to the model as a good page nor used as a fallback."""
    dead_norm = {_norm_url(u) for u in dead_urls}
    return {u for u in fetched_ok if _norm_url(u) not in dead_norm}


def repair_message(dead_urls: List[str], fetched_ok: Set[str]) -> str:
    """Feedback handed back to the model for one repair round."""
    dead = "\n".join(f"- {u}" for u in dead_urls)
    fetched = "\n".join(f"- {u}" for u in sorted(fetched_ok)) or "(keine)"
    return (
        "URL_NICHT_ERREICHBAR: Diese von dir ausgegebenen Referenz-URLs sind nicht "
        "erreichbar (HTTP 404/410) und wurden vermutlich halluziniert oder verändert:\n"
        f"{dead}\n\n"
        "Erfinde KEINE URLs und rate keine Pfade. Verwende ausschließlich Seiten, die "
        "du in diesem Lauf tatsächlich erfolgreich abgerufen hast, oder entferne die "
        "betroffene Referenz. Tatsächlich abgerufene Seiten:\n"
        f"{fetched}\n\n"
        "Rufe danach EmitPrograms erneut mit korrigierter `sources`-Liste auf "
        "(sources[0] = funktionierende Hauptseite)."
    )


def _fallback_url(prog: ScrapedProgram, fetched_ok: Set[str]) -> Optional[str]:
    """A reachable stand-in when every source of a program died: prefer one of its
    own (surviving) sources, else any successfully fetched URL."""
    fetched_norm = {_norm_url(u) for u in fetched_ok}
    for s in prog.sources or []:
        if s.url and _norm_url(s.url) in fetched_norm:
            return s.url
    return next(iter(sorted(fetched_ok)), None)


def sanitize(emitted: EmitPrograms, dead_urls: List[str], fetched_ok: Set[str]) -> EmitPrograms:
    """Backstop after the repair round: drop still-dead ``sources`` entries in place.

    Dead entries are removed (the ranking is preserved, so the first survivor becomes
    the new main page). If EVERY source died, fall back to a reachable fetched page
    (status downgraded ok→partial); if nothing is reachable at all, mark the program
    ``gave-up:no-content`` but KEEP the (dead) sources so the not-null ``url`` column
    still has a value and the record keeps its identity. A ``notes`` line records what
    was removed. Give-up programs are left untouched. No guessed URL is substituted.
    """
    dead_norm = {_norm_url(u) for u in dead_urls}
    if not dead_norm:
        return emitted

    for prog in emitted.programs:
        if _is_gaveup(prog):
            continue
        dropped = [s for s in (prog.sources or []) if _norm_url(s.url) in dead_norm]
        if not dropped:
            continue
        surviving = [s for s in (prog.sources or []) if _norm_url(s.url) not in dead_norm]
        notes: List[str] = [
            "Entfernte, nicht erreichbare Referenzen (404/410): "
            + ", ".join(s.url for s in dropped) + "."
        ]
        if surviving:
            prog.sources = surviving
        else:
            fb = _fallback_url(prog, fetched_ok)
            if fb:
                prog.sources = [SourceRef(
                    title="Programmseite", url=fb, type="pdf" if _is_pdf_url(fb) else "html")]
                if prog.status == "ok":
                    prog.status = "partial"
                notes.append("Alle Referenzen waren tot; auf eine abgerufene Seite zurückgefallen.")
            else:
                # keep the dead sources (not-null url) but flag the program honestly
                prog.status = "gave-up:no-content"
                notes.append("Alle Referenzen waren nicht erreichbar.")
        prog.notes = (prog.notes + " " + " ".join(notes)).strip()
    return emitted


def make_probe(client) -> Callable[[str], Verdict]:
    """Build a probe backed by the freshness layer's robust layered fetch.

    Imported lazily so the scraper package doesn't hard-depend on freshness at import
    time. ``client`` is an ``httpx.Client`` (from ``worker.make_client``).
    """
    from src.freshness.worker import fetch_fingerprint

    def probe(url: str) -> Verdict:
        hint = "pdf" if _is_pdf_url(url) else "html"
        try:
            fp = fetch_fingerprint(client, url, hint)
        except Exception:  # noqa: BLE001 - an unexpected probe error must not drop a URL
            return "unknown"
        return verdict_from_fingerprint(fp)

    return probe


__all__ = [
    "fetched_ok_urls",
    "verdict_from_fingerprint",
    "program_ref_urls",
    "dead_refs",
    "partition_fetched",
    "repair_message",
    "sanitize",
    "make_probe",
]
