"""LangChain tools the scraper agent uses to gather content.

Two tools; the parts that are fragile as *prompt instructions* are enforced here in *code*:

* ``scrape_page``  — fetch a URL as markdown, with a context budget
  applied automatically (small pages pass through; large pages are keyword-filtered
  or routed server-side to ``extract``, so a 200 KB page can never flood context).
* ``extract_page`` — server-side structured extraction for a known URL.

Both share a process-wide throttle (a minimum gap between requests + a longer wait
and retry on a rate-limit hit) — the dominant constraint on the ScrapeGraph Free
plan. The per-program *scrape budget* (stop after ~N fetches, then emit) is enforced
in ``graph.call_model`` by counting prior tool calls, mirroring how the extractor
stops offering its NUTS tool.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

from langchain_core.tools import tool

from src.assistants.scraper import sgai_client

logger = logging.getLogger(__name__)

# --- Context-budget threshold (bytes) ---------------------------------------------
# At or below this, a scraped page is returned whole; above it, only the funding-
# relevant excerpt (hard-capped to this size) is returned. There is no automatic
# escalation to server-side extraction — that is the agent's explicit choice via
# extract_page, so scrape_page is always a single 1-credit request.
_SMALL_BYTES = int(os.environ.get("SCRAPER_SMALL_BYTES", 8 * 1024))

# --- Throttle settings ---------------------------------------------------------
_REQUEST_GAP_S = float(os.environ.get("SCRAPER_REQUEST_GAP_S", 6.0))
_RATELIMIT_WAIT_S = float(os.environ.get("SCRAPER_RATELIMIT_WAIT_S", 60.0))
_SERVER_RETRY_WAIT_S = float(os.environ.get("SCRAPER_SERVER_RETRY_WAIT_S", 3.0))
_MAX_RETRIES = int(os.environ.get("SCRAPER_MAX_RETRIES", 2))

# Funding-relevant section keywords (German). Used to keep only the useful slice
# of an oversized page, echoing the `rg -i -C3 "Euro|Förderhöhe|..."` rule.
_KEYWORDS = re.compile(
    r"(euro|förder|foerder|frist|deadline|antrag|berechtigt|voraussetzung|"
    r"gefördert|gefoerdert|zuschuss|höhe|hoehe|bewerb|richtlinie|zielgruppe)",
    re.IGNORECASE,
)

def _fields_schema(fields: list[str]) -> dict:
    """Build a JSON schema from the field names the agent asked for.

    Each field is required and nullable, so the server-side extractor must return
    every one — with an explicit ``null`` where the document is silent (rather than
    silently omitting it). The agent owns *which* fields; this only enforces the
    structure of the answer.
    """
    return {
        "type": "object",
        "properties": {f: {"type": ["string", "null"]} for f in fields},
        "required": list(fields),
        "additionalProperties": False,
    }


_throttle_lock = threading.Lock()
_last_request_ts = 0.0


def _is_rate_limited(err: Exception) -> bool:
    msg = str(err).lower()
    return (
        "429" in msg
        or ("rate" in msg and "limit" in msg)
        or "too many requests" in msg
    )


def _is_server_error(err: Exception) -> bool:
    """Transient upstream 5xx from ScrapeGraph (e.g. 502 on a slow PDF) — worth a retry."""
    msg = str(err).lower()
    return any(
        s in msg
        for s in ("502", "503", "504", "bad gateway", "service unavailable", "gateway timeout")
    )


def _throttled(fn, *args, **kwargs):
    """Run ``fn`` respecting the inter-request gap; retry on rate-limit + transient 5xx."""
    global _last_request_ts
    for attempt in range(_MAX_RETRIES + 1):
        with _throttle_lock:
            gap = time.monotonic() - _last_request_ts
            if gap < _REQUEST_GAP_S:
                time.sleep(_REQUEST_GAP_S - gap)
            _last_request_ts = time.monotonic()
        try:
            return fn(*args, **kwargs)
        except Exception as err:  # noqa: BLE001 - decide retry vs propagate
            if attempt < _MAX_RETRIES and (_is_rate_limited(err) or _is_server_error(err)):
                wait = _RATELIMIT_WAIT_S if _is_rate_limited(err) else _SERVER_RETRY_WAIT_S
                logger.warning(
                    "Transient SGAI error (attempt %d/%d); waiting %.0fs: %s",
                    attempt + 1, _MAX_RETRIES, wait, str(err)[:120],
                )
                time.sleep(wait)
                continue
            raise
    raise RuntimeError("unreachable")


def _relevant_slice(markdown: str, cap: int = _SMALL_BYTES) -> str:
    """Keep only funding-relevant sections of an oversized page, capped to ``cap``."""
    lines = markdown.splitlines()
    keep = [False] * len(lines)
    for i, line in enumerate(lines):
        if _KEYWORDS.search(line):
            for j in range(max(0, i - 3), min(len(lines), i + 4)):
                keep[j] = True
    picked = [ln for ln, k in zip(lines, keep) if k]
    sliced = "\n".join(picked) if picked else markdown[:cap]
    return sliced.encode("utf-8")[:cap].decode("utf-8", "ignore")


@tool
def scrape_page(url: str) -> str:
    """Rufe eine Webseite ab und gib ihren Textinhalt als Markdown zurück. Der
    günstige Standard (1 Kredit) — greife zuerst hierzu.

    Kleine Seiten werden vollständig zurückgegeben; größere Seiten werden auf ihren
    förderrelevanten Auszug gekürzt (hart begrenzt, damit dein Kontext nie überflutet
    wird). Dies ist immer EIN einzelner Abruf — es eskaliert nie von selbst. Fehlt im
    Auszug einer großen Seite eine konkrete Angabe, oder ist die Seite ein langes
    bindendes PDF, nutze ``extract_page``, um das ganze Dokument serverseitig zu lesen.
    """
    try:
        markdown = _throttled(sgai_client.scrape_markdown, url)
    except Exception as err:  # surfaced to the agent so it can mark gave-up
        logger.error("scrape_page failed for %s: %s", url, err)
        return f"SCRAPE_FAILED for {url}: {type(err).__name__}: {err}"

    if not markdown or not markdown.strip():
        return (
            f"SCRAPE_EMPTY for {url}: no content returned (possible JS-only page, "
            f"login wall, or block)."
        )

    size = len(markdown.encode("utf-8"))
    if size <= _SMALL_BYTES:
        return markdown
    # Large page: return only the funding-relevant excerpt (capped to ~_SMALL_BYTES),
    # staying a single 1-credit scrape. The agent decides whether the missing detail is
    # worth an explicit extract_page call.
    logger.info("scrape_page: %s is ~%d KB; returning capped excerpt", url, size // 1024)
    return (
        f"[NOTE: page is ~{size // 1024} KB; showing the funding-relevant excerpt only "
        f"(~{_SMALL_BYTES // 1024} KB max). If a fact you need is missing, call "
        f"extract_page('{url}', ...) to read the page fully.]\n\n" + _relevant_slice(markdown)
    )


@tool
def extract_page(url: str, prompt: str, fields: list[str]) -> str:
    """Lies ein ganzes Dokument serverseitig und gib die von DIR benannten Felder als
    JSON zurück. Bewusst einsetzen — teurer als scrape_page (serverseitige Extraktion).

    Am besten für ein langes bindendes PDF (Förderrichtlinie / Merkblatt) oder wenn im
    Auszug einer großen Seite Fakten fehlen. Das Dokument wird auf dem Server
    verarbeitet und gelangt nie in deinen Kontext.

    Args:
        url: das zu lesende Dokument / die Seite.
        prompt: erkläre auf Deutsch, was du brauchst und wie dieses Dokument zu
            interpretieren ist.
        fields: die Feldnamen, die du noch brauchst, z. B.
            ["antragsberechtigte", "was_gefoerdert", "nicht_gefoerdert",
             "foerderhoehe", "fristen", "antragstellung", "kontakt"].
            Wähle nur die Felder, die du wirklich noch brauchst. Jedes kommt als String
            zurück oder ``null``, wenn das Dokument dazu nichts sagt — ein null heißt,
            die Angabe fehlt hier wirklich (anderswo suchen oder status: partial),
            nicht, dass sie übersehen wurde.
    """
    schema = _fields_schema(fields) if fields else None
    try:
        result = _throttled(sgai_client.extract, url, prompt, schema)
    except Exception as err:  # noqa: BLE001
        logger.error("extract_page failed for %s: %s", url, err)
        return f"EXTRACT_FAILED for {url}: {type(err).__name__}: {err}"

    data = result.get("data", result)
    if fields and isinstance(data, dict):
        # Normalise so EVERY requested field is present (null if the extractor omitted
        # it) — a code-side guarantee independent of whether SGAI honours `required`.
        data = {f: data.get(f) for f in fields}
        return json.dumps(data, ensure_ascii=False, indent=2)
    return str(data)


# Executable tools only. EmitPrograms is the terminal answer tool and is handled
# by the graph's respond node, not executed here.
SCRAPER_TOOLS = [scrape_page, extract_page]

__all__ = ["scrape_page", "extract_page", "SCRAPER_TOOLS"]
