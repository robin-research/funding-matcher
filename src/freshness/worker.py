"""Freshness / obsolescence worker — per-source, history-based (docs/freshness-detection.md).

Each sweep checks every **Referenz** (source_meta.sources) of a program individually,
records a per-sweep signature into that source's rolling log, and lets the pure
``classify(anchor, history)`` decide its state. The program-level flag/badge/grid on
funding_programs is the **aggregate** of its sources, so what the curator sees per source
always explains the program's status. Anchor + last-successful content are stored per
source so the nature of a change can be shown (git-style diff for HTML, header delta for
PDF — see diff.py).

Fully free: HTML via GET + line-normalized-text hash, PDFs via HEAD (Content-Length +
Last-Modified; ETag ignored) — falling back to a byte-hash GET when a chunked server sends
no length/timestamp headers. Sources that would come back 'unverifiable' (bot-blocked
40x, or a JS-thin body) get one Layer-1.5 retry with a real browser TLS/HTTP-2 fingerprint
(curl_cffi) — this recovers passive anti-bot denials (Akamai/Cloudflare fingerprint blocks)
without a headless browser. Still JS-thin? We then try an embedded content island
(Next.js/Nuxt/JSON-LD, Layer 1.6) before giving up. Only genuine client-rendered SPAs and
active JS challenges remain 'unverifiable' (SGAI / future browser layer).

    uv run --env-file .env python -m src.freshness.worker
"""

from __future__ import annotations

import hashlib
import html as html_mod
import json
import logging
import os
import re
import ssl
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar
from urllib.parse import urlsplit

import httpx
from supabase import Client, create_client

from src.freshness import suppress
from src.freshness.diff import interpret, is_pdf_snapshot, pdf_snapshot
from src.freshness.pdf_text import extract_pdf_text

try:  # optional: browser-TLS-fingerprint client for the Layer-1.5 anti-bot retry
    from curl_cffi import requests as _cffi_requests  # type: ignore
except ImportError:  # degrade gracefully — blocked sources just stay „Manuell"
    _cffi_requests = None

logger = logging.getLogger(__name__)

# --- config (env) --------------------------------------------------------------
_DATASET = os.environ.get("FRESHNESS_DATASET", "default")
_BATCH = int(os.environ.get("FRESHNESS_BATCH", "20"))
_POLL_S = float(os.environ.get("FRESHNESS_POLL_S", "30"))
_CHECK_INTERVAL_S = int(os.environ.get("FRESHNESS_CHECK_INTERVAL_S", str(24 * 3600)))
# Programs are checked by a bounded thread pool; the request gap below is applied PER HOST, so
# distinct funder domains run in parallel while any single site still sees ≥ _REQUEST_GAP_S
# spacing. Set FRESHNESS_CONCURRENCY=1 to force the old fully-serial behaviour.
_CONCURRENCY = max(1, int(os.environ.get("FRESHNESS_CONCURRENCY", "8")))
_REQUEST_GAP_S = float(os.environ.get("FRESHNESS_REQUEST_GAP_S", "1.0"))
_JS_THIN_BYTES = int(os.environ.get("FRESHNESS_JS_THIN_BYTES", "800"))
_HTTP_TIMEOUT_S = float(os.environ.get("FRESHNESS_HTTP_TIMEOUT_S", "20"))
_USER_AGENT = os.environ.get(
    "FRESHNESS_USER_AGENT",
    "ROBIN-FreshnessBot/1.0 (+funding-program change detection)",
)
_IMPERSONATE = os.environ.get("FRESHNESS_IMPERSONATE", "chrome")
_IMPERSONATE_ENABLED = os.environ.get("FRESHNESS_IMPERSONATE_ENABLED", "1") != "0"
_ISLAND_ENABLED = os.environ.get("FRESHNESS_ISLAND_ENABLED", "1") != "0"
# Minimum canonical-JSON size for an embedded island to be trusted as the page's content
# signal (below this it's probably just config/analytics state → leave the source „Manuell").
_ISLAND_MIN_BYTES = int(os.environ.get("FRESHNESS_ISLAND_MIN_BYTES", "600"))
_HISTORY_N = int(os.environ.get("FRESHNESS_HISTORY_N", "30"))
# Content trail for the change-triage agent: the last few CHANGED `last_content` snapshots, so the
# agent can see whether a hunk's spot takes a different value each check (recurring → ignore) or
# changed once and stuck (one-time → adopt). Full content (re-sliceable by anchor). See
# docs/change-triage-agent.md.
_SNAPSHOT_N = int(os.environ.get("FRESHNESS_SNAPSHOT_N", "5"))
# Event-driven triage: enqueue a triage event for each obsolete program so the outbox-triage worker
# judges it as work appears (instead of a manual batch). Off → obsolete programs wait for a
# manual `python -m src.assistants.change_triage.run` batch. See docs/change-triage-agent.md.
_TRIAGE_ENQUEUE = os.environ.get("FRESHNESS_TRIAGE_ENQUEUE", "1") not in ("0", "false", "")
# Offline-repair: enqueue the rescraper for a program with a settled-Offline source (see classify —
# a source only counts as unreachable after it fails K consecutive checks, so this never fires on a
# transient blip). The rescraper may repair OR remove such a source (removal is eligible by
# construction; only the never-orphan floor still guards it). Cooldown-guarded so an unrepairable
# program isn't re-queued every sweep.
_RESCRAPE_OFFLINE_ENQUEUE = os.environ.get("FRESHNESS_RESCRAPE_OFFLINE", "1") not in ("0", "false", "")
_RESCRAPE_OFFLINE_COOLDOWN_DAYS = int(os.environ.get("RESCRAPE_OFFLINE_COOLDOWN_DAYS", "7"))
# Collapse a same-signature re-check that lands within this window (baseline/worker race or
# a restart) so the rolling log doesn't get duplicate boxes seconds apart. Well below 6h.
_MIN_RECHECK_GAP_S = int(os.environ.get("FRESHNESS_MIN_RECHECK_GAP_S", "300"))
# SGAI escalation — inline in the per-source pipeline: the moment a basic check comes back
# „Nur mit JavaScript lesbar", that source is rendered with SGAI in the SAME pass (see
# src/freshness/sgai.py). On by default; re-rendered on its own interval (6h dev; raise for
# prod so JS pages are SGAI-checked less often than the free sweep). Baseline escalates too.
_JS_REASON = "Nur mit JavaScript lesbar"
# Phrases a genuine „not found" page shows in its TITLE / main heading. Checked there (not in
# the whole body): a soft-404 serving the real page often still contains „nicht gefunden"
# somewhere in its chrome, but its title/H1 is the real page's, not an error's. Deliberately
# only multi-word phrases — no bare „404", which as a substring would false-match embedded
# numbers in a real title (e.g. „Programm 1404").
_NOT_FOUND_MARKERS = (
    "nicht gefunden", "not found", "seite nicht", "existiert nicht", "page not found",
)
_SGAI_ENABLED = os.environ.get("FRESHNESS_SGAI_ENABLED", "1") == "1"
# 0 = render a JS page every time its program is checked (as regular as free pages). Raise to
# render less often than the free sweep if SGAI credits get tight.
_SGAI_INTERVAL_S = int(os.environ.get("FRESHNESS_SGAI_INTERVAL_S", "0"))
_SGAI_MAX_FAILURES = int(os.environ.get("FRESHNESS_SGAI_MAX_FAILURES", "3"))
# A source SGAI has given up on (check_mode='manual') is not a permanent blind spot: retry it on
# this slow cadence (default 30 days) — a success brings it back, a failure resets the timer.
_MANUAL_RETRY_S = int(os.environ.get("FRESHNESS_MANUAL_RETRY_S", str(30 * 24 * 3600)))
# SGAI is a single account-level API with its own rate/concurrency limit — independent of the
# per-host HTTP throttle. Cap concurrent SGAI renders across ALL pool threads (default 1 = the
# old effective behaviour: one render at a time). Raise only if your SGAI plan allows it; a
# rate-limit error counts as a failed render and would wrongly burn the give-up budget.
_SGAI_CONCURRENCY = max(1, int(os.environ.get("FRESHNESS_SGAI_CONCURRENCY", "1")))
# obsolete debounce: a source is flagged only once the last K *content* checks all
# differ from the anchor (a page that keeps flapping back to the anchor value stays ok).
_SETTLE_K = int(os.environ.get("FRESHNESS_SETTLE_K", "3"))

_UNREACHABLE = "UNREACHABLE"
_UNVERIFIABLE = "UNVERIFIABLE"
_SPECIALS = (_UNREACHABLE, _UNVERIFIABLE)

# Access-denied statuses mean "a real page is there but bot-protection blocks free HTTP"
# — that's un-checkable (→ unverifiable / „Manuell"), NOT gone (→ unreachable / „Offline").
_BLOCKED_CODES = frozenset({401, 403, 429, 451})

# --- normalization -------------------------------------------------------------
_SCRIPT_STYLE = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1>", re.I | re.S)
_BR = re.compile(r"<br\s*/?>", re.I)
_BLOCK = re.compile(r"</(p|div|li|ul|ol|tr|table|h[1-6]|section|article|header|footer)\s*>", re.I)
# A tag: '<' … '>', but an attribute VALUE may itself contain '>' (e.g. data-title="<strong>x</strong>").
# So skip over quoted runs rather than stopping at the first '>' — else the rest of the tag leaks
# into the „visible text" as attribute soup (class=… href=… >).
# HTML comments are never visible text — strip them wholesale (incl. WP-Rocket/optimizer debug
# comments whose only change is a timestamp). Done BEFORE _TAG, which otherwise chokes on a lone
# apostrophe inside a comment (its quote-run rule never closes) and leaks the comment into the text.
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG = re.compile(r"""<(?:[^>"']|"[^"]*"|'[^']*')*>""")
_WS_INLINE = re.compile(r"[ \t\f\v]+")
# Invisible / zero-width / bidi format chars that flicker in and out of pages (BOM U+FEFF,
# zero-width spaces/joiners, soft hyphen, LRM/RLM, bidi embeds, word joiner). Left in, a line
# holding only one of these survives normalization and causes a spurious diff / hash flip.
_INVISIBLE = re.compile("[­​-‏‪-‮⁠-⁯﻿]")
_LINE_SEP = re.compile("[  ]")  # Unicode line/paragraph separators -> newlines
# C0/C1 control bytes except tab/newline, built at runtime so NO literal control byte
# lives in this source. NUL (U+0000) especially is REJECTED by Postgres text/jsonb — a
# page carrying one would crash the source upsert and wedge the whole program.
_CONTROL = re.compile(
    "[" + "".join(chr(c) for c in [*range(0, 9), 11, 12, *range(14, 32), *range(127, 160)]) + "]"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _age_seconds(now_iso: str, past_iso: str) -> float:
    """Seconds between two ISO timestamps; inf if unparseable (so callers treat it as old)."""
    try:
        return (datetime.fromisoformat(now_iso) - datetime.fromisoformat(past_iso)).total_seconds()
    except (ValueError, TypeError):
        return float("inf")


def _finalize(t: str) -> str:
    """Canonicalize to stable line-structured text (shared by HTML + Markdown paths): NFC so
    equivalent text hashes identically, U+2028/2029 → newlines, drop invisible/BOM/bidi chars,
    collapse intra-line whitespace, drop empty lines."""
    t = unicodedata.normalize("NFC", t)
    t = _LINE_SEP.sub("\n", t)
    t = _INVISIBLE.sub("", t)
    t = _CONTROL.sub("", t)       # drop NUL / control bytes (Postgres-unsafe)
    lines = [_WS_INLINE.sub(" ", ln).strip() for ln in t.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def normalize_html(raw: str) -> str:
    """Line-structured visible text from HTML: block tags → newlines, drop inline tags,
    unescape, then finalize. The stored content diffs cleanly and the hash is over this text."""
    t = _COMMENT.sub(" ", raw)
    t = _SCRIPT_STYLE.sub(" ", t)
    t = _BR.sub("\n", t)
    t = _BLOCK.sub("\n", t)
    t = _TAG.sub(" ", t)
    t = html_mod.unescape(t)
    return _finalize(t)


def normalize_markdown(md: str) -> str:
    """Line-structured text from SGAI Markdown. Markdown is ALREADY text — we must NOT run the
    HTML tag-stripper over it (its `<[^>]+>` would eat literal '<'/'>' in funding thresholds
    like „< 50.000 €" or List<T>). Only unescape entities + finalize."""
    return _finalize(html_mod.unescape(md or ""))


def _sha16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _content_sig(content: str, rules) -> str:
    """Signature of line-based content with the curator's harmless slots dropped. With no
    rules this is exactly _sha16(content), so the common path is unchanged."""
    return _sha16("\n".join(suppress.apply((content or "").split("\n"), rules)))


def _norm_url(url: str) -> str:
    s = (url or "").strip().lower()
    s = re.sub(r"^https?://", "", s)
    s = re.sub(r"^www\.", "", s)
    s = s.split("#", 1)[0].split("?", 1)[0]
    return s.rstrip("/")


def _is_pdf_url(url: str) -> bool:
    return url.split("?", 1)[0].strip().lower().endswith(".pdf")


# --- throttle (per host) -------------------------------------------------------
# One gap per DOMAIN, not globally: with the thread pool, requests to different funder sites
# proceed in parallel, while two requests to the SAME host are always ≥ _REQUEST_GAP_S apart.
# We reserve each host's next slot under a short lock (no sleeping while holding it), so
# concurrent requests to one host queue deterministically and other hosts never block.
_throttle_lock = threading.Lock()
_host_next: Dict[str, float] = {}

# Global gate for SGAI renders (a shared, account-rate-limited API) — held around the paid call
# only, so it caps concurrent SGAI requests without serialising the free HTTP sweep. See sgai.py.
_sgai_gate = threading.BoundedSemaphore(_SGAI_CONCURRENCY)


def _throttle(url: str) -> None:
    host = (urlsplit(url).hostname or "").lower()
    with _throttle_lock:
        now = time.monotonic()
        earliest = _host_next.get(host, 0.0)
        wait = earliest - now
        # reserve this host's slot: the next request to it may go no earlier than +gap
        _host_next[host] = (earliest if wait > 0 else now) + _REQUEST_GAP_S
    if wait > 0:
        time.sleep(wait)


# --- SSL fallback --------------------------------------------------------------
# Many funder sites ship an incomplete certificate chain (missing intermediate CA).
# Browsers paper over it (chain caching / AIA fetching); httpx/OpenSSL does not, so a
# verified GET raises and the source would be wrongly marked "unreachable". Since this is
# a read-only freshness check of public content (no secrets sent; scraped text is data,
# not instructions), we retry over an UNVERIFIED connection on a TLS-verify failure only —
# a broken chain must not read as offline. Genuine connect/DNS/timeout errors still fail.
_T = TypeVar("_T")
_insecure_client: Optional[httpx.Client] = None
_insecure_lock = threading.Lock()


def _get_insecure_client() -> httpx.Client:
    global _insecure_client
    with _insecure_lock:
        if _insecure_client is None:
            _insecure_client = httpx.Client(
                timeout=httpx.Timeout(_HTTP_TIMEOUT_S),
                headers={"User-Agent": _USER_AGENT},
                verify=False,
            )
        return _insecure_client


def _is_ssl_verify_error(err: BaseException) -> bool:
    e: Optional[BaseException] = err
    while e is not None:
        if isinstance(e, ssl.SSLCertVerificationError):
            return True
        e = e.__cause__ or e.__context__
    return False


def _ssl_fallback(primary: httpx.Client, fn: Callable[[httpx.Client], _T]) -> _T:
    """Run ``fn`` with the verifying client; on a TLS *verification* failure retry once
    with the shared insecure client. Other transport errors propagate unchanged."""
    try:
        return fn(primary)
    except httpx.TransportError as err:
        if _is_ssl_verify_error(err):
            logger.debug("TLS verify failed, retrying insecurely")
            return fn(_get_insecure_client())
        raise


# --- fetch one source → fingerprint (sig + content) ----------------------------
def _pdf_fp_from_bytes(data: bytes) -> Dict[str, Any]:
    """Fingerprint a PDF from its raw bytes (see docs/freshness-detection.md).

    Prefers the extracted **text** as the change signal, so the card shows a real line diff (and
    rules / the triage agent apply), and a cosmetic re-export — new /ModDate, identical content,
    different bytes — correctly reads as *unchanged*. What we can't read as text (scan, encrypted,
    corrupt, broken fonts) falls back to the byte hash and is marked ``pdf_bytes`` so the UI can say
    the system cannot tell what changed. The byte sha rides along as an INFORMATIONAL marker in both
    cases — never part of the signature (that would resurrect the re-export false positive)."""
    if not data:
        return {"kind": "unverifiable", "reason": "Leere Datei"}
    byte_sha = hashlib.sha256(data).hexdigest()[:16]
    text = extract_pdf_text(data)
    if text:
        return {"kind": "pdf", "content": text, "sig": _sha16(text),
                "method": "pdf_text", "pdf_sha": byte_sha}
    snap = pdf_snapshot(len(data), content_hash=byte_sha)
    return {"kind": "pdf", "content": snap, "sig": _sha16(snap),
            "method": "pdf_bytes", "pdf_sha": byte_sha}


def _pdf_bytes_fp(client: httpx.Client, url: str) -> Dict[str, Any]:
    """GET a PDF and fingerprint it (text if readable, else byte hash — see _pdf_fp_from_bytes).
    Always fetches the body rather than trusting Content-Length/Last-Modified, which flap on
    re-serves and produced spurious „geändert"."""
    try:
        r = _ssl_fallback(client, lambda c: c.get(url, follow_redirects=True))
    except httpx.TimeoutException:
        return {"kind": "unreachable", "reason": "Zeitüberschreitung"}
    except Exception as err:  # noqa: BLE001
        logger.debug("pdf byte-GET failed for %s: %s", url, err)
        return {"kind": "unreachable", "reason": "Verbindungsfehler"}
    if r.status_code in _BLOCKED_CODES:
        return {"kind": "unverifiable", "reason": f"HTTP {r.status_code} – blockiert"}
    if r.status_code >= 400:
        return {"kind": "unreachable", "reason": f"HTTP {r.status_code}"}
    return _pdf_fp_from_bytes(r.content or b"")


# --- embedded content island (Layer 1.6: recover JS-thin pages for free) ---------
# Many "JS-thin" funder pages are server-rendered frameworks (Next.js/Nuxt) that ship the
# real content as a JSON blob in the shell — invisible to the visible-text normalizer, but
# a valid, stable change signal. We hash that island instead of giving up to „Manuell".
# Conservative by design: take only the content sub-tree, drop infra/build keys (false-
# positive sources), require a substantial payload; anything ambiguous stays „Manuell".
_NEXT_DATA_RE = re.compile(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.I | re.S)
_NUXT_DATA_RE = re.compile(r'<script[^>]+id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.I | re.S)
_LDJSON_RE = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.I | re.S)
# Narrow denylist: only unambiguous build/session/infra keys — never content-ish names like
# date/deadline/amount/version (dropping those would risk a FALSE NEGATIVE on a real change).
_VOLATILE_KEYS = frozenset({
    "buildid", "nonce", "csrf", "csrftoken", "_csrf", "requestid", "request_id",
    "traceid", "trace_id", "spanid", "sessionid", "session_id", "__n_ssg", "__n_ssp",
    "isfallback", "gsp", "gssp", "assetprefix", "runtimeconfig",
})


def _strip_volatile(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_volatile(v) for k, v in obj.items() if k.lower() not in _VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_strip_volatile(v) for v in obj]
    return obj


def _canon(obj: Any) -> str:
    # sorted keys + indent → order-stable AND diff-friendly (git-style diffs in the UI)
    return json.dumps(_strip_volatile(obj), sort_keys=True, ensure_ascii=False, indent=2)


def _extract_content_island(html: str) -> Optional[Tuple[str, str]]:
    """Return (canonical_content, label) from an embedded JSON island, or None. Only accepts
    a payload ≥ _ISLAND_MIN_BYTES so config-only blobs don't masquerade as content."""
    if not _ISLAND_ENABLED:
        return None
    m = _NEXT_DATA_RE.search(html)
    if m:  # Next.js: content lives under props.pageProps (buildId etc. sit OUTSIDE props)
        try:
            data = json.loads(m.group(1).strip())
            props = data.get("props") or {}
            s = _canon(props.get("pageProps", props))
            if len(s.encode("utf-8")) >= _ISLAND_MIN_BYTES:
                return s, "__NEXT_DATA__"
        except Exception:  # noqa: BLE001 - malformed island → fall through
            pass
    m = _NUXT_DATA_RE.search(html)
    if m:  # Nuxt 3 serialized state
        try:
            s = _canon(json.loads(m.group(1).strip()))
            if len(s.encode("utf-8")) >= _ISLAND_MIN_BYTES:
                return s, "__NUXT_DATA__"
        except Exception:  # noqa: BLE001
            pass
    blocks = _LDJSON_RE.findall(html)
    if blocks:  # structured schema.org content (Organization/Event/Article…)
        parsed = []
        for b in blocks:
            try:
                parsed.append(json.loads(b.strip()))
            except Exception:  # noqa: BLE001
                continue
        if parsed:
            s = _canon(parsed)
            if len(s.encode("utf-8")) >= _ISLAND_MIN_BYTES:
                return s, "ld+json"
    return None


def _announces_not_found(text: str) -> bool:
    """True if the page declares itself a 404 in its <title> or first <h1> — the reliable
    signal for a genuine error page (a soft-404 that serves the real content keeps the real
    page's title/heading)."""
    head = ""
    for pat in (r"<title[^>]*>(.*?)</title>", r"<h1[^>]*>(.*?)</h1>"):
        m = re.search(pat, text or "", re.I | re.S)
        if m:
            head += " " + re.sub(r"<[^>]+>", " ", m.group(1))
    head = head.lower()
    return any(mk in head for mk in _NOT_FOUND_MARKERS)


def _fp_from_response(status: int, headers: Dict[str, str], text: str, url: str) -> Dict[str, Any]:
    """Map a fetched HTTP response (from httpx OR the impersonation client) → fingerprint."""
    if status in _BLOCKED_CODES:  # bot-protection → un-checkable, not gone
        return {"kind": "unverifiable", "reason": f"HTTP {status} – blockiert"}
    ctype = headers.get("content-type", "").lower()
    is_pdf = "application/pdf" in ctype or _is_pdf_url(url)
    if status >= 400:
        # Soft-404 recovery: some CMSs return a 404 status but SERVE THE REAL PAGE (a browser
        # shows it regardless of status). If the body is substantial HTML without a „not found"
        # marker, treat it as reachable content. Genuine error pages (thin, or „nicht gefunden")
        # and non-404 codes stay unreachable.
        if status == 404 and not is_pdf:
            body = normalize_html(text)
            if len(body.encode("utf-8")) >= _JS_THIN_BYTES and not _announces_not_found(text):
                return {"kind": "html", "content": body, "sig": _sha16(body), "method": "direct"}
        return {"kind": "unreachable", "reason": f"HTTP {status}"}
    if is_pdf:
        # A PDF reached via an HTML-typed reference (server sent application/pdf). Byte-hash the
        # body we have — same content-based signal as the main PDF path, ignores re-serves.
        raw = (text or "").encode("utf-8", "ignore")
        if not raw:
            return {"kind": "unverifiable", "reason": "Leere Datei"}
        snap = pdf_snapshot(len(raw), content_hash=hashlib.sha256(raw).hexdigest()[:16])
        return {"kind": "pdf", "content": snap, "sig": _sha16(snap), "method": "direct"}
    body = normalize_html(text)
    if len(body.encode("utf-8")) < _JS_THIN_BYTES:
        # Layer 1.6: before declaring „Manuell", try a trustworthy embedded content island.
        island = _extract_content_island(text)
        if island is not None:
            content, label = island
            logger.info("freshness: recovered content island (%s, %d B) for %s",
                        label, len(content.encode("utf-8")), url)
            return {"kind": "html", "content": content, "sig": _sha16(content), "method": "island"}
        return {"kind": "unverifiable", "reason": _JS_REASON}
    return {"kind": "html", "content": body, "sig": _sha16(body), "method": "direct"}


def _impersonate_fingerprint(url: str, hint_type: str) -> Optional[Dict[str, Any]]:
    """Layer-1.5 retry: refetch with a real browser TLS/HTTP-2 fingerprint (curl_cffi) to
    get past passive anti-bot denials (Akamai/Cloudflare fingerprint blocks). Returns a
    fingerprint dict, or None if the client is absent or the request errored. verify is off
    so a broken cert chain doesn't defeat the retry too (read-only public content)."""
    if _cffi_requests is None or not _IMPERSONATE_ENABLED:
        return None
    _throttle(url)
    try:
        r = _cffi_requests.get(
            url, impersonate=_IMPERSONATE, timeout=_HTTP_TIMEOUT_S,
            allow_redirects=True, verify=False,
        )
    except Exception as err:  # noqa: BLE001
        logger.debug("impersonate fetch failed for %s: %s", url, err)
        return None
    if hint_type == "pdf":
        # curl_cffi gives the real bytes → fingerprint them the same way as the direct PDF path
        # (extracted text when readable, else byte hash), rather than HTML-parsing a binary body.
        if r.status_code in _BLOCKED_CODES:
            return {"kind": "unverifiable", "reason": f"HTTP {r.status_code} – blockiert"}
        if r.status_code >= 400:
            return {"kind": "unreachable", "reason": f"HTTP {r.status_code}"}
        return _pdf_fp_from_bytes(r.content or b"")
    headers = {k.lower(): v for k, v in r.headers.items()}
    return _fp_from_response(r.status_code, headers, r.text or "", url)


def fetch_fingerprint(client: httpx.Client, url: str, hint_type: str) -> Dict[str, Any]:
    """kind in {html, pdf, unreachable, unverifiable}; html/pdf also carry sig + content.
    On an 'unverifiable' result (bot-block / JS-thin), retry once with a browser fingerprint
    before giving up — many funder WAFs deny only our non-browser TLS fingerprint."""
    _throttle(url)
    try:
        if hint_type == "pdf":
            fp = _pdf_bytes_fp(client, url)  # always hash the bytes (ignores re-serve timestamps)
        else:
            r = _ssl_fallback(client, lambda c: c.get(url, follow_redirects=True))
            fp = _fp_from_response(
                r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.text, url
            )
    except httpx.TimeoutException as err:
        logger.debug("fetch timed out for %s: %s", url, err)
        fp = {"kind": "unreachable", "reason": "Zeitüberschreitung"}
    except Exception as err:  # noqa: BLE001
        logger.debug("fetch failed for %s: %s", url, err)
        fp = {"kind": "unreachable", "reason": "Verbindungsfehler"}

    # Layer-1.5 browser-fingerprint retry. Worth it for a passive block ('unverifiable') AND
    # for a bare connection reset ('Verbindungsfehler'): some sites drop our non-browser TLS
    # fingerprint at the transport layer (RST) instead of returning 403, so httpx sees a
    # connection error while a real browser gets through. A timeout / 4xx / DNS failure is
    # genuinely gone, so those are left as Offline.
    conn_reset = fp["kind"] == "unreachable" and fp.get("reason") == "Verbindungsfehler"
    if fp["kind"] == "unverifiable" or conn_reset:
        retry = _impersonate_fingerprint(url, hint_type)
        if retry:
            if retry["kind"] in ("html", "pdf"):
                # attribute the win to the browser fingerprint (unless an island did the work)
                if retry.get("method") == "direct":
                    retry["method"] = "impersonate"
                return retry
            # A bot-block (403) hides the real status. If the browser-fingerprint fetch gets
            # through to a genuine error (e.g. 404 gone), that verdict is more accurate than
            # „blockiert" — prefer it so a dead reference shows as Offline, not „Manuell".
            if str(fp.get("reason", "")).endswith("blockiert"):
                return retry
    return fp


def _token(fp: Dict[str, Any]) -> str:
    kind = fp["kind"]
    if kind in ("html", "pdf"):
        return fp["sig"]
    return _UNVERIFIABLE if kind == "unverifiable" else _UNREACHABLE


def _extract_sources(prog: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Monitored Referenzen only — source_meta.sources (what the curator sees/edits), minus any a
    curator flagged ``check: false`` (a reference that isn't really a source of the description:
    kept on the program but excluded from freshness). The MAIN reference (index 0 = the program's
    link) is always checked, regardless of the flag. No url fallback."""
    sm = prog.get("source_meta") or {}
    out: List[Tuple[str, str]] = []
    seen = set()
    for idx, s in enumerate(sm.get("sources") or []):
        u = (s or {}).get("url")
        if not u or u in seen:
            continue
        if idx != 0 and (s or {}).get("check") is False:
            continue  # curator excluded this reference from freshness monitoring
        seen.add(u)
        stype = (s.get("type") or "").lower()
        out.append((u, "pdf" if stype == "pdf" or _is_pdf_url(u) else "html"))
    return out


# --- classification (pure) -----------------------------------------------------
def classify(anchor: Optional[str], history: List[Dict[str, Any]]) -> str:
    """(anchor, rolling log) → ok | obsolete | unreachable | unverifiable.

    Reachability and content BOTH settle before they flip the badge. A source is *obsolete* once
    its last K *content* checks all differ from the anchor — it left the known-good snapshot and
    hasn't returned. A source is *unreachable* ("Offline") once it's genuinely, repeatedly down —
    NOT on a single transient miss: a source that was never reachable (no known-good snapshot) is
    Offline on its first miss, but one that WAS reachable only goes Offline after the last K
    consecutive checks all miss, so a lone availability blip doesn't flip it (or its whole program)
    Offline. A page that keeps flapping back to the anchor (A B A B …) stays ok. Obsolete is the
    curator/agent inbox: every hash drift lands here to be judged meaningful or suppressed with an
    Ignore rule — classify only decides *that* the content moved, never *whether* it matters.
    See docs/freshness-detection.md."""
    sigs = [e.get("sig") for e in (history or []) if e.get("sig")]
    if not sigs:
        return "ok"
    last = sigs[-1]
    if last == _UNVERIFIABLE:
        return "unverifiable"
    if last == _UNREACHABLE:
        ever_reachable = anchor is not None or any(s not in _SPECIALS for s in sigs)
        trailing_misses = 0
        for s in reversed(sigs):
            if s != _UNREACHABLE:
                break
            trailing_misses += 1
        if not ever_reachable or trailing_misses >= _SETTLE_K:
            return "unreachable"
        # transient blip on a previously-reachable source → judge it by content, ignoring the miss
    if last == anchor:
        return "ok"
    if anchor is None:  # no known-good snapshot yet → nothing to be obsolete against
        return "ok"
    content = [s for s in sigs if s not in (_UNVERIFIABLE, _UNREACHABLE)]
    if not content:
        return "ok"
    lastk = content[-_SETTLE_K:]
    if len(lastk) >= _SETTLE_K and all(s != anchor for s in lastk):
        return "obsolete"
    return "ok"


_STATUS_COL = {"ok": None, "obsolete": "changed",
               "unverifiable": "unverifiable", "unreachable": "unreachable"}
_COL_STATUS = {v: k for k, v in _STATUS_COL.items()}  # stored col → classify status
# Aggregate = the most-significant per-source state.
_STATUS_PRIORITY = ["obsolete", "unreachable", "unverifiable", "ok"]


def _worst(statuses: List[str]) -> str:
    for s in _STATUS_PRIORITY:
        if s in statuses:
            return s
    return "ok"


def _apply_aggregate(
    sb: Client, pid: str, statuses: List[str], now: str,
    prev_obsolete: bool = False, prev_changed_at: Optional[str] = None,
) -> str:
    """Write the program-level worst-of state (badge/filters) from its per-source statuses and return
    the aggregate. Because obsolete programs are re-checked every sweep, ``source_changed_at`` is
    stamped only on the TRANSITION into obsolete and preserved while it stays obsolete — otherwise it
    would read „gerade geändert" on every re-check."""
    agg = _worst(statuses) if statuses else "ok"
    update: Dict[str, Any] = {
        "source_checked_at": now,
        "source_check_status": _STATUS_COL[agg],
        "is_obsolete": agg == "obsolete",
    }
    if agg == "obsolete":
        update["source_changed_at"] = (prev_changed_at if prev_obsolete else None) or now
        if not prev_obsolete:
            logger.info("program=%s → obsolete", pid)
    sb.table("funding_programs").update(update).eq("id", pid).execute()
    return agg


def _has_major_change(sb: Client, pid: str) -> bool:
    """True if the program has any active source with a pending MAJOR change awaiting human approval
    (drives the „Handlungsbedarf" gate — such a program is NOT auto-triaged/rescraped)."""
    rows = (
        sb.table("program_source_freshness").select("id")
        .eq("program_id", pid).is_("deleted_at", "null")
        .not_.is_("major_change_at", "null").limit(1).execute().data or []
    )
    return bool(rows)


def _enqueue_triage(sb: Client, pid: str) -> None:
    """Fire-and-forget: enqueue a change-triage event for an obsolete program (no-op if one is
    already pending — the partial unique index dedups). The outbox-triage worker judges it; it skips
    precisely via triage_sig if nothing actually changed. See docs/change-triage-agent.md."""
    if not _TRIAGE_ENQUEUE:
        return
    try:
        sb.rpc("enqueue_program_triage", {"p_program_id": pid}).execute()
    except Exception as err:  # noqa: BLE001 - enqueue must never wedge a sweep (e.g. pre-migration)
        logger.debug("triage enqueue failed for %s: %s", pid, err)


def _enqueue_rescrape_offline(sb: Client, pid: str, rescrape_checked_at: Optional[str], now: str) -> None:
    """A settled-unreachable program → enqueue an offline-repair rescrape (the agent tries to find a
    working URL for a dead source, discoverable from a reachable page). Cooldown-guarded via
    ``rescrape_checked_at`` so an unrepairable program isn't re-run every sweep."""
    if not _RESCRAPE_OFFLINE_ENQUEUE:
        return
    if rescrape_checked_at:
        try:
            t = datetime.fromisoformat(str(rescrape_checked_at).replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - t).days < _RESCRAPE_OFFLINE_COOLDOWN_DAYS:
                return  # still within cooldown
        except ValueError:
            pass
    try:
        sb.rpc("enqueue_program_rescrape", {"p_program_id": pid}).execute()
    except Exception as err:  # noqa: BLE001 - enqueue must never wedge a sweep (e.g. pre-migration)
        logger.debug("offline rescrape enqueue failed for %s: %s", pid, err)


def recompute_program(sb: Client, pid: str, now: str) -> None:
    """Recompute a program's aggregate from its stored per-source rows (used after an
    out-of-band SGAI update, without re-running the HTTP sweep)."""
    rows = _load_source_rows(sb, pid).values()
    statuses = [_COL_STATUS.get(r.get("status"), "ok") for r in rows]
    _apply_aggregate(sb, pid, statuses, now)


# --- DB access -----------------------------------------------------------------
def init_supabase(settings) -> Client:
    return create_client(settings.get_supabase_url_for_container(), settings.supabase_service_role_key)


_PROG_FIELDS = "id,source_meta,is_obsolete,source_changed_at,rescrape_checked_at"


def _load_source_rows(sb: Client, program_id: str) -> Dict[str, Dict[str, Any]]:
    # Only ACTIVE sources — a soft-deleted (deleted_at) reference is excluded from the sweep and the
    # program-badge aggregation (it stays in the row, so a revert can reactivate it with its history).
    rows = (
        sb.table("program_source_freshness").select("*")
        .eq("program_id", program_id).is_("deleted_at", "null").execute().data or []
    )
    return {r["url"]: r for r in rows}


def _push_snapshot(snaps: List[Dict[str, Any]], at: str, sig: str, content: str) -> List[Dict[str, Any]]:
    """Append a CHANGED content snapshot to the ring buffer (dedupe a consecutive identical sig),
    keep the last _SNAPSHOT_N. Full content so the trail is re-sliceable by a hunk's anchors — the
    change-triage agent's recurring-vs-one-time signal. See docs/change-triage-agent.md."""
    snaps = list(snaps or [])
    if snaps and snaps[-1].get("sig") == sig:
        return snaps
    return (snaps + [{"at": at, "sig": sig, "content": content}])[-_SNAPSHOT_N:]


def _update_source(
    sb: Client, program_id: str, url: str, hint: str,
    fp: Dict[str, Any], row: Optional[Dict[str, Any]], baseline: bool, now: str,
) -> str:
    """Upsert one source's freshness row; return its classify status (ok/obsolete/...)."""
    token = _token(fp)
    content = fp.get("content")
    is_content = token not in _SPECIALS
    _rules = (row or {}).get("ignore_rules") or []
    # Apply the curator's harmless-slot rules to ANY line-based content — HTML *and* text-extracted
    # PDFs. (This used to be html-only, which was fine while PDFs had no diff and so could never
    # carry a rule; now that a readable PDF is diffed like HTML, a PDF rule must count here too, or
    # the token would never match the rule-applied anchor_sig and the source would flag forever.)
    # For an unreadable PDF the content is a `len=…;sha=…` snapshot, which no rule can match anyway.
    if is_content and _rules:
        token = _content_sig(content or "", _rules)
    hist = (row.get("history") if row else None) or []
    snaps = (row.get("content_snapshots") if row else None) or []
    # trail of observed content over time (kept across adopts / re-baselines) — recurrence signal.
    if is_content:
        fields_snaps = _push_snapshot(snaps, now, token, content or "")
    else:
        fields_snaps = None
    # A PDF that flips representation (extracted text ⇄ byte snapshot — e.g. a text PDF replaced by
    # a scan) cannot be diffed against its old anchor. Re-baseline instead of showing garbage.
    if is_content and fp.get("kind") == "pdf" and row and row.get("anchor_content") is not None:
        if is_pdf_snapshot(row["anchor_content"]) != is_pdf_snapshot(content or ""):
            logger.info("pdf representation flipped for %s → re-baselining", url)
            baseline = True
    anchor_sig = row.get("anchor_sig") if row else None
    entry: Dict[str, Any] = {"at": now, "sig": token}
    if not is_content and fp.get("reason"):  # why a check was unreachable/unverifiable
        entry["reason"] = fp["reason"]
    # how this check was verified (direct/impersonate/island); null on a failed check —
    # so a non-null method always describes how the CURRENT verified status was obtained.
    fields: Dict[str, Any] = {
        "program_id": program_id, "url": url, "source_type": hint,
        "method": fp.get("method"), "updated_at": now,
    }

    if baseline or not hist:
        anchor_sig = token if is_content else None
        fields.update({
            "anchor_sig": anchor_sig, "anchor_at": now if is_content else None,
            "anchor_content": content if is_content else None,
            "last_sig": token if is_content else None,
            "last_content": content if is_content else None,
            "last_success_at": now if is_content else None,
            "history": [entry],
        })
        new_hist = [entry]
    else:
        # debounce: a same-signature re-check seconds after the last one (baseline/worker
        # race, restart) refreshes state but adds no duplicate box to the log.
        dup = bool(hist) and hist[-1].get("sig") == token and \
            _age_seconds(now, hist[-1].get("at") or "") < _MIN_RECHECK_GAP_S
        new_hist = hist if dup else (hist + [entry])[-_HISTORY_N:]
        fields["history"] = new_hist
        if anchor_sig is None and is_content:  # adopt first verifiable content as anchor
            anchor_sig = token
            fields.update({"anchor_sig": token, "anchor_at": now, "anchor_content": content})
        if is_content:  # remember the last SUCCESSFUL content (for diffs)
            fields.update({"last_sig": token, "last_content": content, "last_success_at": now})

    if fields_snaps is not None:
        fields["content_snapshots"] = fields_snaps
    # PDF byte sha: INFORMATIONAL only, never part of the signature (folding it in would resurrect
    # the cosmetic-re-export false positive). When the bytes move but the content sig does NOT, the
    # file was re-issued with identical text → record it for the card; do NOT flag the source.
    pdf_sha = fp.get("pdf_sha")
    if pdf_sha:
        fields["pdf_byte_sha"] = pdf_sha
        prev_sha = (row or {}).get("pdf_byte_sha")
        if prev_sha and prev_sha != pdf_sha and (row or {}).get("last_sig") == token:
            fields["pdf_reissued_at"] = now
    status = classify(anchor_sig, new_hist)
    fields["status"] = _STATUS_COL[status]
    # Major-change gate: when a change first SETTLES to obsolete, flag it if most of the known-good
    # content vanished (redesign/hijack fingerprint — see diff._is_major_change). Stamped on the
    # TRANSITION into obsolete only (like source_changed_at), so a human „Genehmigen" that clears the
    # flag isn't re-set on the next sweep while the source is still obsolete. Cleared on recovery.
    if status != "obsolete":
        fields["major_change_at"] = None
    elif is_content and (row or {}).get("status") != "changed":
        major = interpret(hint, (row or {}).get("anchor_content"), content, _rules).get("major")
        fields["major_change_at"] = now if major else (row or {}).get("major_change_at")
    else:
        fields["major_change_at"] = (row or {}).get("major_change_at")  # preserve while obsolete
    # „offline seit": stamp when a source first goes unreachable, preserve while it stays offline,
    # clear on recovery. Informational (shown on hover over the source's Offline badge) — not part
    # of the signature, doesn't drive obsolescence.
    fields["unreachable_since"] = ((row or {}).get("unreachable_since") or now) if status == "unreachable" else None
    sb.table("program_source_freshness").upsert(fields, on_conflict="program_id,url").execute()
    return status


def _sgai_due(row: Optional[Dict[str, Any]], now: str) -> bool:
    at = (row or {}).get("sgai_checked_at")
    return not at or _age_seconds(now, at) >= _SGAI_INTERVAL_S


def _escalatable(reason: Optional[str]) -> bool:
    """A free-track unverifiable that SGAI is worth a try on: JS-only, OR a hard bot-block
    (curl_cffi already failed) — SGAI's browser sometimes passes it. PDFs never reach here
    (caller gates on hint=='html'); the 3-strike give-up bounds the spend on the ones it can't."""
    return reason == _JS_REASON or (isinstance(reason, str) and reason.endswith("blockiert"))


def _check_source(sb: Client, client: httpx.Client, pid: str, url: str, hint: str,
                  row: Optional[Dict[str, Any]], baseline: bool, now: str) -> str:
    """Full layered pipeline for ONE reference, atomically: basic HTTP (+ curl_cffi + island),
    and — when that comes back JS-only — SGAI right here in the same pass. Returns the source's
    classify status for the program aggregate."""
    mode = (row or {}).get("check_mode", "free") if not baseline else "free"

    if mode == "manual":  # SGAI gave up → human-only, but retry on the slow cadence (not permanent)
        at = (row or {}).get("sgai_checked_at")
        if _SGAI_ENABLED and hint == "html" and (not at or _age_seconds(now, at) >= _MANUAL_RETRY_S):
            import src.freshness.sgai as _sgai  # lazy: avoids an import cycle
            return _sgai.render_and_store(sb, pid, url, row, now)  # success → back to 'sgai'; else timer resets
        return _COL_STATUS.get((row or {}).get("status"), "ok")

    if mode == "sgai":  # known JS page — re-render on its OWN cadence, else keep last result
        if not _sgai_due(row, now):
            return _COL_STATUS.get((row or {}).get("status"), "ok")
        import src.freshness.sgai as _sgai  # lazy: avoids an import cycle
        return _sgai.render_and_store(sb, pid, url, row, now)

    # free track: basic layered fetch; escalate inline (same pass) when it's JS-only or a
    # hard bot-block — HTML only, since SGAI renders pages, not PDF bytes.
    fp = fetch_fingerprint(client, url, hint)
    if _SGAI_ENABLED and hint == "html" and fp.get("kind") == "unverifiable" \
            and _escalatable(fp.get("reason")):
        import src.freshness.sgai as _sgai
        return _sgai.render_and_store(sb, pid, url, row, now)
    return _update_source(sb, pid, url, hint, fp, row, baseline, now)


def process_program(sb: Client, client: httpx.Client, prog: Dict[str, Any], baseline: bool = False) -> None:
    pid = prog["id"]
    sources = _extract_sources(prog)
    now = _now()

    if not sources:  # no Referenzen → nothing to monitor
        sb.table("funding_programs").update({
            "is_obsolete": False, "source_check_status": None,
            "source_changed_at": None, "source_checked_at": now,
        }).eq("id", pid).execute()
        return

    existing = _load_source_rows(sb, pid)
    statuses: List[str] = []
    for url, hint in sources:
        try:
            statuses.append(_check_source(sb, client, pid, url, hint, existing.get(url), baseline, now))
        except Exception as err:  # noqa: BLE001 - one bad source must NOT wedge the whole program
            logger.exception("source check failed program=%s url=%s: %s", pid, url, err)
            statuses.append("unverifiable")  # flag it, but let the program finish (checked_at set)

    # SOFT-delete rows for Referenzen that were removed from source_meta (kept + revertible, not
    # destroyed — the freshness history survives so a revert can bring the reference back).
    stale = set(existing) - {u for u, _ in sources}
    if stale:
        sb.table("program_source_freshness").update({"deleted_at": now, "updated_at": now}) \
            .eq("program_id", pid).in_("url", list(stale)).execute()

    # Program-level state = the worst-of the per-source statuses. No aggregate grid: "does
    # this program have a problem?" is the badge; per-source grids + diffs live in the card.
    # Pass the prior obsolete state so source_changed_at is stamped only on the transition, not
    # on every re-check of an already-obsolete program.
    agg = _apply_aggregate(sb, pid, statuses, now,
                           prev_obsolete=bool(prog.get("is_obsolete")), prev_changed_at=prog.get("source_changed_at"))
    # Event-driven triage: enqueue whenever the program is obsolete (coarse). The outbox-triage
    # worker decides precisely (skips via triage_sig if the diff hasn't changed since last judged).
    # Only from the sweep path — NOT recompute_program (which apply_triage calls) → no self-trigger.
    if agg == "obsolete":
        # A MAJOR change (redesign/hijack — most of the known-good content gone) is NOT auto-triaged
        # or rescraped: the program is frozen (old content keeps serving) and routed to the human
        # „Handlungsbedarf" queue. Only enqueue triage when nothing on this program is gated.
        if not _has_major_change(sb, pid):
            _enqueue_triage(sb, pid)
    elif agg == "unreachable":
        # a source is down and won't self-heal → let the rescraper try to repair the reference list
        _enqueue_rescrape_offline(sb, pid, prog.get("rescrape_checked_at"), now)


def select_due(sb: Client, cutoff_iso: str) -> List[Dict[str, Any]]:
    # NB: obsolete (Veraltet) programs are re-checked too — so a curator always reviews the CURRENT
    # diff (further changes keep it fresh; a revert to the anchor auto-clears it). Least-recently-
    # checked first balances flagged vs. fresh. (Partial-accept seeds a settled grid so classify
    # keeps a still-changed source obsolete without flickering.)
    base = sb.table("funding_programs").select(_PROG_FIELDS).eq("dataset", _DATASET)
    never = base.is_("source_checked_at", "null").limit(_BATCH).execute().data or []
    if len(never) >= _BATCH:
        return never
    due = (
        sb.table("funding_programs").select(_PROG_FIELDS)
        .eq("dataset", _DATASET)
        .lt("source_checked_at", cutoff_iso)
        .order("source_checked_at", desc=False)
        .limit(_BATCH - len(never))
        .execute().data or []
    )
    return never + due


def make_client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(_HTTP_TIMEOUT_S), headers={"User-Agent": _USER_AGENT})


# --- concurrency ---------------------------------------------------------------
# Each pool thread owns its Supabase + httpx client (postgrest's sync client isn't safe to
# share across threads; per-thread clients also give each worker its own connection pool).
_tlocal = threading.local()


def _worker_clients(settings) -> Tuple[Client, httpx.Client]:
    tl = _tlocal
    if getattr(tl, "sb", None) is None:
        tl.sb = init_supabase(settings)
        tl.http = make_client()
    return tl.sb, tl.http


def _process_one(settings, prog: Dict[str, Any], baseline: bool) -> None:
    """Run one program on a pool thread. Never raises — a single bad program (or a failed
    client init) is logged and isolated so it can't sink the rest of the batch."""
    try:
        sb, http = _worker_clients(settings)
        process_program(sb, http, prog, baseline=baseline)
    except Exception as err:  # noqa: BLE001
        logger.exception("Failed program=%s: %s", prog.get("id"), err)


def process_programs(settings, progs: List[Dict[str, Any]], baseline: bool, executor: ThreadPoolExecutor) -> None:
    """Process a set of programs concurrently on the pool, waiting for all to finish. Programs
    are independent (distinct rows), and per-host throttling keeps each funder site polite while
    different sites run in parallel. Exceptions are swallowed per program by ``_process_one``."""
    for f in [executor.submit(_process_one, settings, prog, baseline) for prog in progs]:
        f.result()


def main() -> None:
    from src.config import get_settings

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    sb = init_supabase(settings)  # main-thread client, used only for selecting due programs
    logger.info(
        "Starting freshness worker (per-source; dataset=%s, batch=%d, concurrency=%d, interval=%ds, "
        "K=%d, N=%d, sgai=%s@%ds)",
        _DATASET, _BATCH, _CONCURRENCY, _CHECK_INTERVAL_S, _SETTLE_K, _HISTORY_N,
        "on" if _SGAI_ENABLED else "off", _SGAI_INTERVAL_S,
    )
    executor = ThreadPoolExecutor(max_workers=_CONCURRENCY, thread_name_prefix="freshness")
    try:
        while True:
            try:
                cutoff = (datetime.now(timezone.utc) - timedelta(seconds=_CHECK_INTERVAL_S)).isoformat()
                progs = select_due(sb, cutoff)
                if not progs:
                    time.sleep(_POLL_S)
                    continue
                logger.info("Checking %d program(s)", len(progs))
                process_programs(settings, progs, False, executor)
            except Exception as err:  # noqa: BLE001
                logger.exception("Worker loop error: %s", err)
                time.sleep(min(_POLL_S * 2, 60))
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    main()
