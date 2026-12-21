"""No-network unit tests for the freshness worker (docs/freshness-detection.md).

Covers the pure logic — classify() over a rolling log, per-source token/aggregate helpers,
Referenzen extraction — plus process_program's baseline/monitor/no-sources branches via a
fake Supabase client. No HTTP or DB.
"""

from __future__ import annotations

import types

import httpx
import pytest

from src.freshness import worker as w

A, B, C, D, E, F = "aaaa", "bbbb", "cccc", "dddd", "eeee", "ffff"
U, X = w._UNVERIFIABLE, w._UNREACHABLE


def _hist(*sigs):
    return [{"at": f"t{i}", "sig": s} for i, s in enumerate(sigs)]


# --- classify ------------------------------------------------------------------
@pytest.mark.parametrize(
    "name, anchor, sigs, expected",
    [
        ("stable at anchor", A, (A, A, A, A, A), "ok"),
        ("one-off flip → hold", A, (A, A, A, A, B), "ok"),
        ("changed & settled (K)", A, (A, A, B, B, B), "obsolete"),
        # churn folds into obsolete: last K content checks all differ from the anchor.
        ("monotonic drift away from anchor", A, (A, B, C, D, E, F), "obsolete"),
        ("flaps away from anchor (never returns)", A, (A, B, C, B, C), "obsolete"),
        # …but flapping that keeps touching the anchor value stays ok (anchor still fits).
        ("2-state flapping through anchor", A, (A, B, A, B, A, B), "ok"),
        # availability blips don't count as content drift — filtered before the K check.
        ("changed across an outage gap", A, (A, B, X, B, B), "obsolete"),
        ("persistently unverifiable", None, (U, U, U, U), "unverifiable"),
        ("persistently unreachable", None, (X, X, X, X), "unreachable"),
        ("down two then back unchanged", A, (A, A, X, X, A, A, A), "ok"),
        ("single baseline entry", A, (A,), "ok"),
        ("empty history", A, (), "ok"),
        ("settled on anchor after churn", A, (B, C, A, A, A), "ok"),
        # short histories — unverifiable surfaces immediately; unreachable SETTLES like content.
        ("single unverifiable", None, (U,), "unverifiable"),
        ("two unverifiable", None, (U, U), "unverifiable"),
        # reachability settle: a source that WAS reachable rides out a transient blip (< K misses)…
        ("was-reachable, single blip → hold", A, (A, X), "ok"),
        ("was-reachable, two misses → hold", A, (A, X, X), "ok"),
        ("was-reachable, K consecutive misses → offline", A, (A, X, X, X), "unreachable"),
        # …but a source that was NEVER reachable is offline on its very first miss.
        ("never-reachable, first miss → offline", None, (X,), "unreachable"),
        ("one content change unconfirmed (AB)", A, (A, B), "ok"),
        ("recovered after outage", A, (A, X, X, A), "ok"),
    ],
)
def test_classify(name, anchor, sigs, expected):
    assert w.classify(anchor, _hist(*sigs)) == expected, name


def test_classify_ignores_missing_sig_entries():
    hist = [{"at": "t"}, {"at": "t", "sig": A}, {"at": "t", "sig": A}, {"at": "t", "sig": A}]
    assert w.classify(A, hist) == "ok"


# A weather-widget line between stable anchors — the classic churn (now „Veraltet") cause.
_WX_RULE = {"before": ["Wetter"], "after": ["Ende"], "max_gap": 4, "sample": ""}


def test_suppressing_churn_stabilizes_to_ok():
    # With a rule dropping the churny line, every fetch hashes to the SAME suppressed sig →
    # the page that used to read Veraltet now reads Aktuell (classify sees last == anchor).
    def sig(temp):
        return w._content_sig(f"Wetter\n{temp}\nEnde", [_WX_RULE])
    anchor = sig("20C")
    hist = _hist(*[sig(t) for t in ("21C", "22C", "23C", "19C", "27C")])  # raw temps churn
    assert all(e["sig"] == anchor for e in hist)   # rule collapses them all to one sig
    assert w.classify(anchor, hist) == "ok"        # suppressed → Aktuell (else it'd be Veraltet)


def test_suppressing_churn_unmasks_hidden_change_as_obsolete():
    # Weather churns AND a real change hides under it (Betrag 50000 → 30000). Suppressing the
    # weather stops the churn but reveals the settled real change → obsolete (Veraltet).
    def sig(temp, betrag):
        return w._content_sig(f"Wetter\n{temp}\nEnde\nBetrag {betrag}", [_WX_RULE])
    anchor = sig("20C", "50000")
    hist = _hist(*[sig(t, "30000") for t in ("21C", "22C", "23C")])  # weather varies, Betrag settled
    assert w.classify(anchor, hist) == "obsolete"


# --- small helpers -------------------------------------------------------------
def test_norm_url():
    assert w._norm_url("https://www.Foo.de/prog/?utm=x#frag") == "foo.de/prog"
    assert w._norm_url("https://www.foo.de/prog/") == w._norm_url("http://foo.de/prog")


def test_is_ssl_verify_error_detects_wrapped_cause():
    import ssl
    verify = ssl.SSLCertVerificationError("unable to get local issuer certificate")
    wrapped = ConnectionError("boom")
    wrapped.__cause__ = verify
    assert w._is_ssl_verify_error(verify) is True
    assert w._is_ssl_verify_error(wrapped) is True
    # a plain timeout / DNS failure must NOT trigger the insecure retry
    assert w._is_ssl_verify_error(TimeoutError("slow")) is False
    assert w._is_ssl_verify_error(ssl.SSLError("other tls issue")) is False


class _FakeResp:
    def __init__(self, status, text="", headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}


class _FakeRespBytes:
    def __init__(self, status, content=b"", headers=None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}


class _ClientReturning:
    """Minimal httpx-like client whose .get() returns fixed bytes (for _pdf_bytes_fp)."""
    def __init__(self, content):
        self._content = content

    def get(self, *a, **k):
        return _FakeRespBytes(200, self._content)


@pytest.mark.parametrize(
    "status, kind, reason_needle",
    [
        (403, "unverifiable", "403"),   # bot-protection → Manuell, not Offline
        (401, "unverifiable", "401"),
        (429, "unverifiable", "429"),
        (404, "unreachable", "404"),    # genuinely gone → Offline
        (500, "unreachable", "500"),
    ],
)
def test_fetch_status_mapping(monkeypatch, status, kind, reason_needle):
    monkeypatch.setattr(w, "_ssl_fallback", lambda c, fn: _FakeResp(status))
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == kind
    assert reason_needle in fp["reason"]


def test_fetch_timeout_is_unreachable_with_reason(monkeypatch):
    import httpx

    def _boom(c, fn):
        raise httpx.ConnectTimeout("slow")

    monkeypatch.setattr(w, "_ssl_fallback", _boom)
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == "unreachable" and fp["reason"] == "Zeitüberschreitung"


def test_impersonation_recovers_blocked_source(monkeypatch):
    monkeypatch.setattr(w, "_ssl_fallback", lambda c, fn: _FakeResp(403))
    monkeypatch.setattr(w, "_impersonate_fingerprint",
                        lambda url, hint: {"kind": "html", "content": "real page", "sig": "deadbeef"})
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == "html" and fp["sig"] == "deadbeef"


def test_impersonation_not_tried_on_unreachable(monkeypatch):
    monkeypatch.setattr(w, "_ssl_fallback", lambda c, fn: _FakeResp(404))
    called = []
    monkeypatch.setattr(w, "_impersonate_fingerprint",
                        lambda url, hint: called.append(url) or {"kind": "html", "sig": "x"})
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == "unreachable" and called == []  # 404 is gone; no browser retry


def test_impersonation_reveals_true_404_behind_block(monkeypatch):
    # WAF returns 403 to us but the browser fingerprint gets the real 404 → page is gone.
    monkeypatch.setattr(w, "_ssl_fallback", lambda c, fn: _FakeResp(403))
    monkeypatch.setattr(w, "_impersonate_fingerprint",
                        lambda url, hint: {"kind": "unreachable", "reason": "HTTP 404"})
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == "unreachable" and "404" in fp["reason"]


def test_js_thin_not_flipped_to_unreachable_by_retry(monkeypatch):
    # httpx reached it (200) but thin → a contradictory retry-unreachable must NOT flip it.
    monkeypatch.setattr(w, "_ssl_fallback",
                        lambda c, fn: _FakeResp(200, text="<html><body>hi</body></html>",
                                                headers={"content-type": "text/html"}))
    monkeypatch.setattr(w, "_impersonate_fingerprint",
                        lambda url, hint: {"kind": "unreachable", "reason": "HTTP 404"})
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == "unverifiable" and "JavaScript" in fp["reason"]


def test_impersonation_failure_stays_unverifiable(monkeypatch):
    monkeypatch.setattr(w, "_ssl_fallback", lambda c, fn: _FakeResp(403))
    monkeypatch.setattr(w, "_impersonate_fingerprint", lambda url, hint: None)
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == "unverifiable" and "403" in fp["reason"]


def _next_html(page_props: str, build: str = "B1") -> str:
    """A JS-thin Next.js shell: no visible text, real content in __NEXT_DATA__.pageProps."""
    return (
        '<html><body><div id="__next"></div>'
        f'<script id="__NEXT_DATA__" type="application/json">'
        f'{{"props":{{"pageProps":{page_props}}},"buildId":"{build}","page":"/x"}}</script>'
        '</body></html>'
    )


def test_island_recovers_js_thin_next_page():
    html = _next_html('{"title":"Förderung","body":"' + "inhalt " * 120 + '"}')
    fp = w._fp_from_response(200, {"content-type": "text/html"}, html, "https://x/a")
    assert fp["kind"] == "html" and fp["sig"] and '"title": "Förderung"' in fp["content"]


def test_island_ignores_volatile_buildid():
    body = '{"title":"T","body":"' + "x " * 400 + '"}'
    a = w._fp_from_response(200, {}, _next_html(body, build="AAA"), "u")
    b = w._fp_from_response(200, {}, _next_html(body, build="ZZZ"), "u")
    assert a["kind"] == "html" and a["sig"] == b["sig"]  # buildId change ≠ content change


def test_island_detects_real_content_change():
    a = w._fp_from_response(200, {}, _next_html('{"body":"' + "old " * 400 + '"}'), "u")
    b = w._fp_from_response(200, {}, _next_html('{"body":"' + "new " * 400 + '"}'), "u")
    assert a["sig"] != b["sig"]


def test_no_island_stays_unverifiable():
    html = '<html><body><div id="app"></div><script>var x=1</script></body></html>'
    fp = w._fp_from_response(200, {"content-type": "text/html"}, html, "u")
    assert fp["kind"] == "unverifiable"


def test_small_island_not_trusted():
    fp = w._fp_from_response(200, {}, _next_html('{"a":"hi"}'), "u")  # tiny payload
    assert fp["kind"] == "unverifiable"


def test_ldjson_island_recovered():
    ld = '{"@context":"https://schema.org","@type":"Organization","description":"' + "d " * 400 + '"}'
    html = f'<html><body><script type="application/ld+json">{ld}</script></body></html>'
    fp = w._fp_from_response(200, {"content-type": "text/html"}, html, "u")
    assert fp["kind"] == "html" and fp["sig"]


def test_pdf_always_byte_hashed(monkeypatch):
    # PDFs are fingerprinted by hashing the bytes — no Last-Modified in the snapshot, so a
    # re-serve with a new timestamp isn't a change.
    monkeypatch.setattr(w, "_ssl_fallback", lambda c, fn: _FakeRespBytes(200, b"%PDF-1.7 ... bytes ..."))
    fp = w.fetch_fingerprint(None, "https://x/a.pdf", "pdf")
    assert fp["kind"] == "pdf" and fp["sig"]
    assert "sha=" in fp["content"] and "lm=" not in fp["content"]


def test_pdf_bytes_detects_change():
    a = w._pdf_bytes_fp(_ClientReturning(b"AAAA"), "u")
    b = w._pdf_bytes_fp(_ClientReturning(b"BBBB"), "u")
    assert a["sig"] != b["sig"]  # different bytes → different signature


def test_pdf_bytes_blocked_vs_gone(monkeypatch):
    monkeypatch.setattr(w, "_ssl_fallback", lambda c, fn: _FakeRespBytes(403, b""))
    assert w._pdf_bytes_fp(None, "u")["kind"] == "unverifiable"
    monkeypatch.setattr(w, "_ssl_fallback", lambda c, fn: _FakeRespBytes(404, b""))
    assert w._pdf_bytes_fp(None, "u")["kind"] == "unreachable"


def _raise(exc):
    def _fn(*a, **k):
        raise exc
    return _fn


def test_connection_reset_retries_with_browser(monkeypatch):
    # A bare RST (not a timeout) → Verbindungsfehler → browser-fingerprint retry recovers it,
    # so a site that drops our non-browser TLS fingerprint isn't wrongly marked Offline.
    monkeypatch.setattr(w, "_throttle", lambda *a, **k: None)
    monkeypatch.setattr(w, "_ssl_fallback", _raise(httpx.ConnectError("reset")))
    monkeypatch.setattr(w, "_impersonate_fingerprint",
                        lambda u, h: {"kind": "html", "content": "x", "sig": "s", "method": "direct"})
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == "html" and fp["method"] == "impersonate"


def test_timeout_not_retried_with_browser(monkeypatch):
    # A timeout is genuinely slow/gone → stays Offline, no (pointless) browser retry.
    monkeypatch.setattr(w, "_throttle", lambda *a, **k: None)
    monkeypatch.setattr(w, "_ssl_fallback", _raise(httpx.TimeoutException("slow")))
    called = []
    monkeypatch.setattr(w, "_impersonate_fingerprint", lambda u, h: called.append(1))
    fp = w.fetch_fingerprint(None, "https://x/a", "html")
    assert fp["kind"] == "unreachable" and fp["reason"] == "Zeitüberschreitung" and called == []


def test_soft_404_with_real_content_recovers_as_html():
    # server returns 404 but serves the real page → treat as reachable content
    body = "Förderung für Jugendprojekte in der Entwicklungszusammenarbeit. " * 30
    fp = w._fp_from_response(404, {}, body, "https://x/prog")
    assert fp["kind"] == "html" and fp["method"] == "direct"


def test_soft_404_with_body_marker_but_clean_title_recovers():
    # „nicht gefunden" only in footer chrome, real title → still recover (the oberkochen.de case)
    body = ("<title>Bürgerstiftung | Stadt X</title>"
            + "<p>Förderprogramm der Bürgerstiftung.</p>" * 30
            + "<footer>Seite nicht gefunden? Nutzen Sie die Suche.</footer>")
    fp = w._fp_from_response(404, {}, body, "https://x/prog")
    assert fp["kind"] == "html" and fp["method"] == "direct"


def test_real_404_announced_in_title_stays_unreachable():
    # a genuine error page announces itself in the title, even with substantial chrome
    body = "<title>Seite nicht gefunden</title>" + "<p>Zur Startseite.</p>" * 40
    fp = w._fp_from_response(404, {}, body, "https://x/gone")
    assert fp["kind"] == "unreachable" and fp["reason"] == "HTTP 404"


def test_thin_404_stays_unreachable():
    fp = w._fp_from_response(404, {}, "nichts hier", "https://x/gone")
    assert fp["kind"] == "unreachable"


def test_soft_404_title_with_embedded_number_recovers():
    # a real title containing „404" as part of a number must NOT be mistaken for an error page
    body = "<title>Programm 1404 – Jugendförderung</title>" + "<p>Förderdetails der Jugendförderung im Programm.</p>" * 30
    fp = w._fp_from_response(404, {}, body, "https://x/prog")
    assert fp["kind"] == "html" and fp["method"] == "direct"


def test_impersonate_pdf_byte_hashes(monkeypatch):
    # a PDF blocked at the TLS layer, recovered by curl_cffi → byte-hash its bytes (no lm)
    class _R:
        status_code, content, headers, text = 200, b"%PDF-1.7 real bytes", {}, "ignored"
    monkeypatch.setattr(w, "_cffi_requests", types.SimpleNamespace(get=lambda *a, **k: _R()))
    monkeypatch.setattr(w, "_IMPERSONATE_ENABLED", True)
    monkeypatch.setattr(w, "_throttle", lambda *a, **k: None)
    fp = w._impersonate_fingerprint("https://x/a.pdf", "pdf")
    assert fp["kind"] == "pdf" and "sha=" in fp["content"] and "lm=" not in fp["content"]


def test_update_source_records_method():
    sb = _FakeSB(store={"program_source_freshness": []})
    fp = {"kind": "html", "content": "x", "sig": "s1", "method": "island"}
    w._update_source(sb, "p1", "http://x/a", "html", fp, None, False, "t0")
    assert sb.source_upsert()["method"] == "island"


def test_update_source_records_reason_for_special():
    sb = _FakeSB(store={"program_source_freshness": []})
    fp = {"kind": "unverifiable", "reason": "HTTP 403 – blockiert"}
    w._update_source(sb, "p1", "http://x/a", "html", fp, None, False, "t0")
    entry = sb.source_upsert()["history"][-1]
    assert entry["sig"] == w._UNVERIFIABLE and entry["reason"] == "HTTP 403 – blockiert"


def test_token_from_fingerprint():
    assert w._token({"kind": "html", "sig": "h1"}) == "h1"
    assert w._token({"kind": "pdf", "sig": "p1"}) == "p1"
    assert w._token({"kind": "unreachable"}) == w._UNREACHABLE
    assert w._token({"kind": "unverifiable"}) == w._UNVERIFIABLE


def test_apply_aggregate_stamps_changed_at_only_on_transition():
    # newly obsolete → stamp now
    sb = _FakeSB(store={})
    w._apply_aggregate(sb, "p1", ["obsolete"], "NOW1", prev_obsolete=False, prev_changed_at=None)
    up1 = [p for (t, op, p) in sb.ops if t == "funding_programs"][-1]
    assert up1["is_obsolete"] is True and up1["source_changed_at"] == "NOW1"
    # already obsolete, re-checked → PRESERVE the original changed-at (don't bump every sweep)
    sb2 = _FakeSB(store={})
    w._apply_aggregate(sb2, "p1", ["obsolete"], "NOW2", prev_obsolete=True, prev_changed_at="NOW1")
    up2 = [p for (t, op, p) in sb2.ops if t == "funding_programs"][-1]
    assert up2["source_changed_at"] == "NOW1"


def test_worst_status_priority():
    assert w._worst(["ok", "unreachable", "unverifiable"]) == "unreachable"
    assert w._worst(["unverifiable", "obsolete"]) == "obsolete"
    assert w._worst(["ok", "ok"]) == "ok"
    assert w._worst([]) == "ok"


def test_extract_sources_referenzen_only_no_fallback():
    prog = {"url": "https://x.de/main", "source_meta": {"sources": [
        {"url": "https://x.de/a.pdf", "type": "pdf"},
        {"url": "https://x.de/b"}, {"url": "https://x.de/b"},
    ]}}
    assert w._extract_sources(prog) == [("https://x.de/a.pdf", "pdf"), ("https://x.de/b", "html")]
    # no sources → empty (the main url is NOT a fallback Referenz anymore)
    assert w._extract_sources({"url": "https://x.de/p", "source_meta": {}}) == []


def test_extract_sources_skips_unmonitored_but_always_keeps_main():
    prog = {"source_meta": {"sources": [
        {"url": "https://x/main"},                # idx 0 = main → always checked
        {"url": "https://x/a", "check": False},   # curator-excluded → skipped
        {"url": "https://x/b", "check": True},    # checked
        {"url": "https://x/c"},                   # flag absent → checked
    ]}}
    assert w._extract_sources(prog) == [
        ("https://x/main", "html"), ("https://x/b", "html"), ("https://x/c", "html")]
    # even if the main is (wrongly) flagged, it stays monitored
    assert w._extract_sources({"source_meta": {"sources": [{"url": "https://x/main", "check": False}]}}) \
        == [("https://x/main", "html")]


def test_content_sig_ignores_harmless_slot():
    rule = {"before": ["Cotation"], "after": ["Neues Fenster"], "max_gap": 5}
    a = w._content_sig("Cotation\n103.6 €\nNeues Fenster", [rule])
    b = w._content_sig("Cotation\n99.9 €\nNeues Fenster", [rule])
    assert a == b  # volatile ticker suppressed → same signature
    # without the rule the two differ (so the mechanism is doing the work)
    assert (w._content_sig("Cotation\n103.6 €\nNeues Fenster", [])
            != w._content_sig("Cotation\n99.9 €\nNeues Fenster", []))


def test_normalize_html_strips_comments_even_with_apostrophes():
    # WP-Rocket-style debug comment: a lone apostrophe („isn't") used to break the tag regex and
    # leak the comment (with its changing cached@timestamp) into the visible text.
    html = ("<p>Mehr Informationen</p>"
            "<!-- This website is like a Rocket, isn't it? … Debug: cached@1783681107 -->"
            "<p>Ende</p>")
    out = w.normalize_html(html)
    assert out.splitlines() == ["Mehr Informationen", "Ende"]
    assert "Rocket" not in out and "cached" not in out


def test_normalize_html_is_line_structured():
    out = w.normalize_html("<div>Zeile A</div><p>Zeile B</p><script>x=1</script>")
    assert out.splitlines() == ["Zeile A", "Zeile B"]


def test_normalize_strips_nul_and_control_bytes():
    # NUL is REJECTED by Postgres text/jsonb — it must never reach the stored content
    assert w.normalize_html("<p>a\x00b</p>") == "ab" and "\x00" not in w.normalize_html("<p>\x00</p>")
    assert w.normalize_markdown("a\x07b\x00c") == "abc"  # other C0 control bytes dropped too


# --- per-host throttle + concurrency (fake clock; no real sleeping) -------------
def _fake_clock(monkeypatch):
    clock = [1000.0]
    sleeps: list = []
    monkeypatch.setattr(w.time, "monotonic", lambda: clock[0])

    def fake_sleep(s):
        sleeps.append(s)
        clock[0] += s

    monkeypatch.setattr(w.time, "sleep", fake_sleep)
    w._host_next.clear()
    return sleeps


def test_throttle_spaces_same_host_but_not_across_hosts(monkeypatch):
    sleeps = _fake_clock(monkeypatch)
    gap = w._REQUEST_GAP_S
    w._throttle("https://a.de/1")   # first hit on A → free
    w._throttle("https://a.de/2")   # immediate 2nd on A → waits exactly one gap
    w._throttle("https://b.de/1")   # different host → free (parallel domains don't block)
    assert sleeps == [pytest.approx(gap)]


def test_throttle_serializes_repeated_same_host(monkeypatch):
    sleeps = _fake_clock(monkeypatch)
    gap = w._REQUEST_GAP_S
    for _ in range(3):
        w._throttle("https://same.de/x")  # host reserved +gap each time
    assert sleeps == [pytest.approx(gap), pytest.approx(gap)]  # 1st free, next two spaced


def test_process_programs_runs_all_and_isolates_failures(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(w, "init_supabase", lambda s: object())
    monkeypatch.setattr(w, "make_client", lambda: object())
    seen: list = []
    lock = threading.Lock()

    def fake_pp(sb, http, prog, baseline=False):
        assert sb is not None and http is not None  # per-thread clients were supplied
        if prog["id"] == "bad":
            raise RuntimeError("boom")
        with lock:
            seen.append((prog["id"], baseline))

    monkeypatch.setattr(w, "process_program", fake_pp)
    progs = [{"id": str(i)} for i in range(6)] + [{"id": "bad"}]
    with ThreadPoolExecutor(max_workers=3) as ex:
        w.process_programs("SETTINGS", progs, True, ex)  # must not raise despite the bad program
    assert sorted(i for i, _ in seen) == [str(i) for i in range(6)]  # every good program ran once
    assert all(b is True for _, b in seen)                           # baseline flag threaded through


# --- manual-mode recovery (SGAI give-up is not permanent) -----------------------
_NOW = "2026-07-13T00:00:00+00:00"


def test_manual_source_retries_after_the_interval(monkeypatch):
    import src.freshness.sgai as sgai
    calls: list = []
    monkeypatch.setattr(sgai, "render_and_store", lambda sb, pid, url, row, now: calls.append(url) or "ok")
    monkeypatch.setattr(w, "_SGAI_ENABLED", True)
    row = {"check_mode": "manual", "status": "unverifiable", "sgai_checked_at": "2026-01-01T00:00:00+00:00"}
    st = w._check_source(None, None, "p1", "http://x/js", "html", row, False, _NOW)
    assert calls == ["http://x/js"] and st == "ok"   # ~6 months old → re-attempted, recovered


def test_manual_source_kept_before_the_interval(monkeypatch):
    import src.freshness.sgai as sgai
    calls: list = []
    monkeypatch.setattr(sgai, "render_and_store", lambda *a, **k: calls.append(1) or "ok")
    monkeypatch.setattr(w, "_SGAI_ENABLED", True)
    row = {"check_mode": "manual", "status": "unverifiable", "sgai_checked_at": _NOW}
    st = w._check_source(None, None, "p1", "http://x/js", "html", row, False, _NOW)
    assert calls == [] and st == "unverifiable"      # just retried → left untouched, no SGAI spend


def test_normalize_markdown_keeps_angle_brackets():
    # Markdown is text: literal '<'/'>' (funding thresholds, generics) must survive.
    md = "Projekte < 50.000 EUR und > 3 Jahre\nList<T>"
    assert w.normalize_markdown(md).splitlines() == ["Projekte < 50.000 EUR und > 3 Jahre", "List<T>"]
    # the HTML normalizer would EAT the <...> spans (correct for HTML, WRONG for Markdown)
    assert "<" not in w.normalize_html(md)


def test_normalize_html_drops_invisible_bom_line():
    # a BOM-only line (U+FEFF) must NOT survive - it flickers in/out -> spurious diffs
    out = w.normalize_html("<li>Vertrag widerrufen</li><li>﻿</li><li>Barriere melden</li>")
    assert out.splitlines() == ["Vertrag widerrufen", "Barriere melden"]


def test_normalize_html_strips_tag_with_gt_in_attribute():
    # an attribute value that itself contains HTML (with '>') must be fully stripped, not leaked
    # as attribute soup into the „visible text" (the kubia.nrw data-title case)
    raw = '<a data-title="<strong>Titel</strong> <span>Rest</span>" class="stretched-link" href="/x">Sichtbarer Text</a>'
    assert w.normalize_html(raw) == "Sichtbarer Text"


def test_normalize_html_strips_zero_width_and_nfc():
    # zero-width space inside a word, and a DECOMPOSED umlaut, normalize to the clean form
    assert w.normalize_html("<p>Förder​ung</p>") == "Förderung"
    assert w.normalize_html("<p>grün</p>") == w.normalize_html("<p>grün</p>") == "grün"

# --- process_program (fake Supabase) -------------------------------------------
class _FakeQuery:
    def __init__(self, sb, table):
        self.sb, self.table, self.op, self.payload = sb, table, "select", None
        self.preds = []      # (col, want_null) null-predicates from is_ / not_.is_
        self._neg = False

    def select(self, *a, **k):
        self.op = "select"; return self

    def update(self, payload):
        self.op, self.payload = "update", payload; return self

    def upsert(self, payload, **k):
        self.op, self.payload = "upsert", payload; return self

    def insert(self, payload, **k):
        self.op, self.payload = "insert", payload; return self

    def delete(self):
        self.op = "delete"; return self

    def eq(self, *a, **k):
        return self

    def in_(self, *a, **k):
        return self

    @property
    def not_(self):
        self._neg = True; return self

    def is_(self, col, val):
        # `.is_(col, "null")` → rows where col IS NULL; `.not_.is_(col, "null")` → IS NOT NULL
        self.preds.append((col, not self._neg)); self._neg = False; return self

    def limit(self, *a, **k):
        return self

    def order(self, *a, **k):
        self.sb.orders.append((a[0] if a else None, k.get("desc", False)))
        return self

    def range(self, *a, **k):
        return self

    def execute(self):
        if self.op == "select":
            rows = list(self.sb.store.get(self.table, []))
            for col, want_null in self.preds:
                rows = [r for r in rows if (r.get(col) is None) == want_null]
            return types.SimpleNamespace(data=rows)
        self.sb.ops.append((self.table, self.op, self.payload))
        # Postgrest returns the written row(s); an insert's caller may read them back.
        return types.SimpleNamespace(data=[self.payload] if self.op == "insert" else [])


class _FakeSB:
    def __init__(self, store=None, rpc_data=None):
        self.store = store or {}
        self.ops = []
        self.orders = []      # [(column, desc), ...] recorded from .order()
        self.rpc_calls = []
        self._rpc_data = rpc_data or {}  # {rpc_name: [rows]} returned by .rpc(name).execute()

    def table(self, name):
        return _FakeQuery(self, name)

    def rpc(self, name, params=None):
        self.rpc_calls.append((name, params))
        return types.SimpleNamespace(execute=lambda: types.SimpleNamespace(data=self._rpc_data.get(name, [])))

    def prog_update(self):
        return [p for (t, op, p) in self.ops if t == "funding_programs" and op == "update"][-1]

    def source_upsert(self):
        return [p for (t, op, p) in self.ops if t == "program_source_freshness" and op == "upsert"][-1]


def test_process_program_baseline_sets_anchor_and_source(monkeypatch):
    monkeypatch.setattr(w, "fetch_fingerprint", lambda c, u, h: {"kind": "html", "sig": "s1", "content": "text1"})
    sb = _FakeSB(store={"program_source_freshness": []})
    prog = {"id": "p1", "source_meta": {"sources": [{"url": "http://x/a"}]}, "content_history": []}
    w.process_program(sb, None, prog, baseline=True)
    up = sb.prog_update()
    # program level is just the worst-of per-source status (no aggregate grid)
    assert up["is_obsolete"] is False and up["source_check_status"] is None
    su = sb.source_upsert()
    assert su["anchor_sig"] == "s1" and su["anchor_content"] == "text1" and su["status"] is None


def test_process_program_monitor_obsolete_from_settled_source(monkeypatch):
    monkeypatch.setattr(w, "fetch_fingerprint", lambda c, u, h: {"kind": "html", "sig": B, "content": "new"})
    src = {"url": "http://x/a", "anchor_sig": A, "history": _hist(A, B, B)}
    sb = _FakeSB(store={"program_source_freshness": [src]})
    prog = {"id": "p1", "source_meta": {"sources": [{"url": "http://x/a"}]},
            "content_history": _hist("agg"), "content_anchor": "agg0"}
    w.process_program(sb, None, prog)  # source history → A,B,B,B settled ≠ anchor A
    up = sb.prog_update()
    assert up["is_obsolete"] is True and up["source_check_status"] == "changed"


def test_process_program_no_sources_clears(monkeypatch):
    sb = _FakeSB()
    prog = {"id": "p1", "source_meta": {}, "content_history": []}
    w.process_program(sb, None, prog)
    up = sb.prog_update()
    assert up["is_obsolete"] is False and up["source_check_status"] is None


def test_process_program_mixed_history_lengths(monkeypatch):
    # source A: long history that settles on a change; source B: freshly added (no row).
    monkeypatch.setattr(w, "fetch_fingerprint",
                        lambda c, url, h: {"kind": "html", "sig": B if url.endswith("/a") else "s2", "content": "x"})
    src_a = {"url": "http://x/a", "anchor_sig": A, "history": _hist(A, B, B)}
    sb = _FakeSB(store={"program_source_freshness": [src_a]})  # B has no row yet
    prog = {"id": "p1", "source_meta": {"sources": [{"url": "http://x/a"}, {"url": "http://x/b"}]},
            "content_history": _hist("agg")}
    w.process_program(sb, None, prog)
    up = sb.prog_update()
    assert up["is_obsolete"] is True and up["source_check_status"] == "changed"  # worst-of A(obsolete),B(ok)
    upserts = [p for (t, op, p) in sb.ops if t == "program_source_freshness" and op == "upsert"]
    assert sorted(len(p["history"]) for p in upserts) == [1, 4]  # B baselines to 1, A extends to 4


def test_update_source_debounces_duplicate_within_gap():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 7, 6, 12, 0, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(seconds=30)).isoformat()
    row = {"url": "u", "anchor_sig": A, "history": [{"at": recent, "sig": A}]}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    fp = {"kind": "html", "content": "x", "sig": A, "method": "direct"}
    w._update_source(sb, "p1", "u", "html", fp, row, False, now.isoformat())
    assert len(sb.source_upsert()["history"]) == 1  # duplicate within 5 min → no new box


def test_update_source_appends_after_gap():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 7, 6, 12, 0, 0, tzinfo=timezone.utc)
    old = (now - timedelta(hours=6)).isoformat()
    row = {"url": "u", "anchor_sig": A, "history": [{"at": old, "sig": A}]}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    fp = {"kind": "html", "content": "x", "sig": A, "method": "direct"}
    w._update_source(sb, "p1", "u", "html", fp, row, False, now.isoformat())
    assert len(sb.source_upsert()["history"]) == 2  # a real 6h-later check adds a box


def test_reset_dataset_freshness_chunks_and_clears():
    from src.freshness import baseline as b
    sb = _FakeSB()
    ids = [f"id{i}" for i in range(450)]  # 200 + 200 + 50 → 3 update calls
    b.reset_dataset_freshness(sb, ids, chunk=200)
    updates = [p for (t, op, p) in sb.ops if t == "program_source_freshness" and op == "update"]
    assert len(updates) == 3
    assert "ignore_rules" not in updates[0]  # curation preserved across a re-baseline
    assert updates[0]["history"] == [] and updates[0]["check_mode"] == "free"
    prog_update = [p for (t, op, p) in sb.ops if t == "funding_programs" and op == "update"][-1]
    assert prog_update["source_checked_at"] is None and prog_update["is_obsolete"] is False


def test_check_source_escalates_js_thin_inline(monkeypatch):
    # a basic check that comes back JS-only is rendered with SGAI in the SAME pass
    monkeypatch.setattr(w, "fetch_fingerprint",
                        lambda c, u, h: {"kind": "unverifiable", "reason": w._JS_REASON})
    monkeypatch.setattr(w, "_SGAI_ENABLED", True)
    import src.freshness.sgai as sgai
    seen = []
    monkeypatch.setattr(sgai, "render_and_store",
                        lambda sb, pid, url, row, now: seen.append(url) or "ok")
    sb = _FakeSB(store={"program_source_freshness": []})
    # fires on the monitoring sweep AND on baseline (a fresh re-anchor renders JS up front)
    for baseline in (False, True):
        st = w._check_source(sb, None, "p1", "http://x/a", "html", None, baseline, w._now())
        assert st == "ok"
    assert seen == ["http://x/a", "http://x/a"]  # inline SGAI fired in both


def test_check_source_skips_sgai_when_not_due(monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(w, "_SGAI_INTERVAL_S", 6 * 3600)
    now = datetime(2026, 7, 6, 12, 0, 0, tzinfo=timezone.utc)
    row = {"url": "http://x/a", "check_mode": "sgai", "status": "changed",
           "sgai_checked_at": (now.replace(hour=11)).isoformat()}  # 1h ago → not due
    import src.freshness.sgai as sgai
    monkeypatch.setattr(sgai, "render_and_store",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not render")))
    st = w._check_source(None, None, "p1", "http://x/a", "html", row, False, now.isoformat())
    assert st == "obsolete"  # kept its stored status ('changed'→obsolete), no SGAI call


def test_check_source_manual_untouched(monkeypatch):
    # recently retried → not due for the slow manual re-attempt → kept, no fetch/SGAI
    now = w._now()
    row = {"url": "http://x/a", "check_mode": "manual", "status": "unverifiable", "sgai_checked_at": now}
    st = w._check_source(None, None, "p1", "http://x/a", "html", row, False, now)
    assert st == "unverifiable"


def test_check_source_escalates_hard_403_block(monkeypatch):
    # a hard bot-block (curl_cffi already failed) is now given an SGAI try, too
    monkeypatch.setattr(w, "fetch_fingerprint",
                        lambda c, u, h: {"kind": "unverifiable", "reason": "HTTP 403 - blockiert"})
    monkeypatch.setattr(w, "_SGAI_ENABLED", True)
    import src.freshness.sgai as sgai
    seen = []
    monkeypatch.setattr(sgai, "render_and_store", lambda sb, pid, url, row, now: seen.append(url) or "ok")
    sb = _FakeSB(store={"program_source_freshness": []})
    st = w._check_source(sb, None, "p1", "http://x/a", "html", None, False, w._now())
    assert st == "ok" and seen == ["http://x/a"]


def test_check_source_does_not_escalate_blocked_pdf(monkeypatch):
    # SGAI renders pages, not PDF bytes → a blocked PDF stays „Manuell", no credit spent
    monkeypatch.setattr(w, "fetch_fingerprint",
                        lambda c, u, h: {"kind": "unverifiable", "reason": "HTTP 403 - blockiert"})
    monkeypatch.setattr(w, "_SGAI_ENABLED", True)
    import src.freshness.sgai as sgai
    monkeypatch.setattr(sgai, "render_and_store",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no SGAI on PDF")))
    sb = _FakeSB(store={"program_source_freshness": []})
    st = w._check_source(sb, None, "p1", "http://x/a.pdf", "pdf", None, False, w._now())
    assert st == "unverifiable"


def test_process_program_unreachable_not_obsolete(monkeypatch):
    monkeypatch.setattr(w, "fetch_fingerprint", lambda c, u, h: {"kind": "unreachable"})
    # settled offline: two prior misses + this check's miss = K consecutive → "unreachable".
    src = {"url": "http://x/a", "anchor_sig": A, "history": _hist(A, X, X)}
    sb = _FakeSB(store={"program_source_freshness": [src]})
    prog = {"id": "p1", "source_meta": {"sources": [{"url": "http://x/a"}]}, "content_history": _hist("agg")}
    w.process_program(sb, None, prog)
    up = sb.prog_update()
    assert up["source_check_status"] == "unreachable" and up["is_obsolete"] is False


# --- content_snapshots: the change-triage recurrence trail (docs/change-triage-agent.md) --

def test_push_snapshot_appends_dedupes_and_caps():
    snaps = []
    snaps = w._push_snapshot(snaps, "t0", A, "va")
    snaps = w._push_snapshot(snaps, "t1", A, "va")          # same sig as last → no dup
    assert len(snaps) == 1
    snaps = w._push_snapshot(snaps, "t2", B, "vb")          # changed → appended
    assert [s["sig"] for s in snaps] == [A, B]
    for i, s in enumerate("cdefghij"):                       # overflow past the cap
        snaps = w._push_snapshot(snaps, f"tx{i}", s * 4, s)
    assert len(snaps) == w._SNAPSHOT_N and snaps[-1]["content"] == "j"  # newest kept, oldest dropped


def test_update_source_seeds_snapshot_at_baseline():
    from datetime import datetime, timezone
    now = datetime(2026, 7, 16, 12, 0, 0, tzinfo=timezone.utc).isoformat()
    sb = _FakeSB(store={"program_source_freshness": []})
    fp = {"kind": "html", "content": "Seite v1", "sig": A, "method": "direct"}
    w._update_source(sb, "p1", "u", "html", fp, None, True, now)
    snaps = sb.source_upsert()["content_snapshots"]
    assert len(snaps) == 1 and snaps[0]["content"] == "Seite v1" and snaps[0]["sig"] == A


def test_update_source_appends_changed_snapshot():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 7, 16, 12, 0, 0, tzinfo=timezone.utc)
    old = (now - timedelta(hours=6)).isoformat()
    row = {"url": "u", "anchor_sig": A, "history": [{"at": old, "sig": A}],
           "content_snapshots": [{"at": old, "sig": A, "content": "v1"}]}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    fp = {"kind": "html", "content": "v2", "sig": B, "method": "direct"}
    w._update_source(sb, "p1", "u", "html", fp, row, False, now.isoformat())
    snaps = sb.source_upsert()["content_snapshots"]
    assert [s["content"] for s in snaps] == ["v1", "v2"]   # observed change recorded for the trail


# --- PDF: text as the signal, byte sha as an informational marker -------------------------------

def _pdf_fp(text=None, snap=None, sha="s1"):
    """A PDF fingerprint as _pdf_fp_from_bytes builds it."""
    if text is not None:
        return {"kind": "pdf", "content": text, "sig": w._sha16(text), "method": "pdf_text", "pdf_sha": sha}
    return {"kind": "pdf", "content": snap, "sig": w._sha16(snap), "method": "pdf_bytes", "pdf_sha": sha}


def test_pdf_fp_from_bytes_prefers_text_and_marks_the_method():
    from tests.unit.freshness.test_pdf_text import _blank_pdf, _text_pdf
    readable = w._pdf_fp_from_bytes(_text_pdf())
    assert readable["method"] == "pdf_text" and "Foerderrichtlinie" in readable["content"]
    assert readable["pdf_sha"]                      # byte marker rides along either way
    scan = w._pdf_fp_from_bytes(_blank_pdf())
    assert scan["method"] == "pdf_bytes" and scan["content"].startswith("len=")
    assert w._pdf_fp_from_bytes(b"")["kind"] == "unverifiable"


def test_pdf_cosmetic_reexport_is_not_a_change_but_is_recorded():
    # bytes moved, extracted text identical → the file was re-issued: record it, do NOT flag it.
    text = "Foerderrichtlinie\nAntragsfrist 30.06.2026"
    sig = w._sha16(text)
    row = {"url": "u", "anchor_sig": sig, "last_sig": sig, "anchor_content": text,
           "history": [{"at": "t0", "sig": sig}], "pdf_byte_sha": "OLDSHA"}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    status = w._update_source(sb, "p1", "u", "pdf", _pdf_fp(text=text, sha="NEWSHA"), row, False, "t1")
    up = sb.source_upsert()
    assert status == "ok" and up["status"] is None          # NOT flagged — text is the signal
    assert up["pdf_byte_sha"] == "NEWSHA"
    assert up["pdf_reissued_at"] == "t1"                    # …but the re-issue is recorded


def test_pdf_text_change_still_flags_normally():
    old, new = "Frist 31.12.2025", "Frist 30.06.2026"
    row = {"url": "u", "anchor_sig": w._sha16(old), "last_sig": w._sha16(old), "anchor_content": old,
           "history": [{"at": "t0", "sig": w._sha16(old)}], "pdf_byte_sha": "OLDSHA"}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    w._update_source(sb, "p1", "u", "pdf", _pdf_fp(text=new, sha="NEWSHA"), row, False, "t1")
    up = sb.source_upsert()
    assert up["last_content"] == new
    assert "pdf_reissued_at" not in up                       # a real text change is not a re-issue


def test_pdf_representation_flip_rebaselines():
    # a text PDF replaced by a scan: the snapshot can't be diffed against the old text → re-baseline
    # (anchor := the new representation) instead of showing a garbage diff.
    text = "Foerderrichtlinie\nAntragsfrist 30.06.2026"
    snap = "len=2048;sha=ffff"
    row = {"url": "u", "anchor_sig": w._sha16(text), "last_sig": w._sha16(text),
           "anchor_content": text, "history": [{"at": "t0", "sig": w._sha16(text)}]}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    w._update_source(sb, "p1", "u", "pdf", _pdf_fp(snap=snap, sha="NEWSHA"), row, False, "t1")
    up = sb.source_upsert()
    assert up["anchor_content"] == snap                      # re-baselined onto the new form
    assert up["status"] is None and len(up["history"]) == 1  # fresh grid, not „geändert"


def test_pdf_ignore_rules_are_honoured_by_the_signature():
    # Regression: rules used to be folded into the token for kind=='html' ONLY. That was harmless
    # while PDFs had no diff (so no rule could exist), but a text-extracted PDF IS diffable — a rule
    # on it must count, else the token can never match the rule-applied anchor_sig and the source
    # flags „geändert" forever while the rule appears to do nothing.
    rule = {"id": "r1", "before": ["Kopf", "Anker"], "after": ["Ende"], "max_gap": 4}
    v1 = "Kopf\nAnker\nStand: 01.2026\nEnde"
    v2 = "Kopf\nAnker\nStand: 07.2026\nEnde"          # ONLY the suppressed line moved
    anchor_sig = w._content_sig(v1, [rule])
    row = {"url": "u", "source_type": "pdf", "anchor_sig": anchor_sig, "anchor_content": v1,
           "last_sig": anchor_sig, "history": [{"at": "t0", "sig": anchor_sig}], "ignore_rules": [rule]}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    fp = {"kind": "pdf", "content": v2, "sig": w._sha16(v2), "method": "pdf_text", "pdf_sha": "s2"}
    w._update_source(sb, "p1", "u", "pdf", fp, row, False, "t1")
    up = sb.source_upsert()
    assert up["history"][-1]["sig"] == anchor_sig     # suppressed-only change → same signature
    assert up["status"] is None                        # → stays Aktuell


# --- event-driven triage enqueue (docs/change-triage-agent.md) -----------------------------

def test_process_program_enqueues_triage_when_obsolete(monkeypatch):
    monkeypatch.setattr(w, "fetch_fingerprint", lambda c, u, h: {"kind": "html", "sig": B, "content": "new"})
    src = {"url": "http://x/a", "anchor_sig": A, "history": _hist(A, B, B)}
    sb = _FakeSB(store={"program_source_freshness": [src]})
    prog = {"id": "p1", "source_meta": {"sources": [{"url": "http://x/a"}]}, "content_history": _hist("agg")}
    w.process_program(sb, None, prog)                     # settles obsolete
    assert sb.prog_update()["is_obsolete"] is True
    assert ("enqueue_program_triage", {"p_program_id": "p1"}) in sb.rpc_calls


def test_process_program_flags_major_change_on_a_full_replacement(monkeypatch):
    # most of the known-good content vanished (redesign/hijack) → the source is FROZEN for human
    # approval (major_change_at stamped), not silently processed.
    old = "\n".join(f"old{i}" for i in range(20))
    new = "\n".join(f"new{i}" for i in range(20))
    monkeypatch.setattr(w, "fetch_fingerprint", lambda c, u, h: {"kind": "html", "sig": B, "content": new})
    src = {"url": "http://x/a", "anchor_sig": A, "anchor_content": old, "history": _hist(A, B, B)}
    sb = _FakeSB(store={"program_source_freshness": [src]})
    prog = {"id": "p1", "source_meta": {"sources": [{"url": "http://x/a"}]}, "content_history": _hist("agg")}
    w.process_program(sb, None, prog)
    assert sb.prog_update()["is_obsolete"] is True                  # still Veraltet (old content served)
    assert sb.source_upsert()["major_change_at"] is not None         # gated


def test_process_program_skips_triage_while_a_source_is_gated(monkeypatch):
    # a program with a source already frozen on a major change is NOT auto-triaged — it waits for a
    # human decision in „Handlungsbedarf". The gate flag is preserved across the sweep.
    monkeypatch.setattr(w, "fetch_fingerprint", lambda c, u, h: {"kind": "html", "sig": C, "content": "y"})
    src = {"url": "http://x/a", "anchor_sig": A, "history": _hist(A, B, B), "status": "changed",
           "major_change_at": "2026-08-01T00:00:00+00:00"}
    sb = _FakeSB(store={"program_source_freshness": [src]})
    prog = {"id": "p1", "source_meta": {"sources": [{"url": "http://x/a"}]}, "content_history": _hist("agg")}
    w.process_program(sb, None, prog)
    assert sb.prog_update()["is_obsolete"] is True
    assert not any(n == "enqueue_program_triage" for n, _ in sb.rpc_calls)   # gated → not auto-triaged
    assert sb.source_upsert()["major_change_at"] == "2026-08-01T00:00:00+00:00"  # preserved while obsolete


def test_process_program_does_not_enqueue_when_fresh(monkeypatch):
    monkeypatch.setattr(w, "fetch_fingerprint", lambda c, u, h: {"kind": "html", "sig": A, "content": "x"})
    src = {"url": "http://x/a", "anchor_sig": A, "history": _hist(A, A, A)}
    sb = _FakeSB(store={"program_source_freshness": [src]})
    prog = {"id": "p1", "source_meta": {"sources": [{"url": "http://x/a"}]}, "content_history": _hist("agg")}
    w.process_program(sb, None, prog)                     # stays ok
    assert sb.prog_update()["is_obsolete"] is False
    assert not any(name == "enqueue_program_triage" for name, _ in sb.rpc_calls)


def test_enqueue_triage_respects_the_env_flag(monkeypatch):
    monkeypatch.setattr(w, "_TRIAGE_ENQUEUE", False)
    sb = _FakeSB()
    w._enqueue_triage(sb, "p1")
    assert sb.rpc_calls == []                              # disabled → no enqueue


# --- per-source „offline seit" (unreachable_since) -----------------------------------------------

def test_unreachable_since_stamped_on_first_offline():
    # stamped when the source first SETTLES to offline (this check is the K-th consecutive miss).
    row = {"url": "u", "anchor_sig": A, "history": _hist(A, X, X)}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    fp = {"kind": "unreachable", "reason": "HTTP 404"}
    w._update_source(sb, "p1", "u", "html", fp, row, False, "t1")
    assert sb.source_upsert()["unreachable_since"] == "t1"


def test_unreachable_since_preserved_while_offline():
    row = {"url": "u", "anchor_sig": A, "history": _hist(A, X, X), "unreachable_since": "t0",
           "status": "unreachable"}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    fp = {"kind": "unreachable", "reason": "HTTP 404"}
    w._update_source(sb, "p1", "u", "html", fp, row, False, "t5")
    assert sb.source_upsert()["unreachable_since"] == "t0"     # kept, not reset to now


def test_unreachable_since_cleared_on_recovery():
    row = {"url": "u", "anchor_sig": A, "history": _hist(A, X, X), "unreachable_since": "t0"}
    sb = _FakeSB(store={"program_source_freshness": [row]})
    fp = {"kind": "html", "content": "x", "sig": A, "method": "direct"}   # back online, unchanged
    w._update_source(sb, "p1", "u", "html", fp, row, False, "t9")
    assert sb.source_upsert()["unreachable_since"] is None
