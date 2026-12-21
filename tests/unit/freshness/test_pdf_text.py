"""PDF → text extraction for freshness fingerprinting (docs/freshness-detection.md).

The extracted text IS the change signature, so the two properties that matter are:
  * DETERMINISM — same bytes must always give byte-identical text (this is why no LLM parser and
    why pypdf is pinned exactly);
  * an explicit, structural FAILURE class — what we can't read as text must return None so the
    caller falls back to the byte hash and the card can say so, rather than inventing a diff.
No network: PDFs are built in-memory with pypdf.
"""

from __future__ import annotations

import io

import pytest

from src.freshness.pdf_text import extract_pdf_text

_BODY = ("Foerderrichtlinie 2026 der Stiftung. Antragsfrist 30.06.2026. "
         "Gefoerdert werden Vereine und gemeinnuetzige Organisationen. "
         "Die Foerderhoehe betraegt bis zu 50000 Euro je Vorhaben. "
         "Antraege sind schriftlich einzureichen. Geltungsbereich Baden-Wuerttemberg.")


def _text_pdf(body: str = _BODY) -> bytes:
    """A minimal but VALID text PDF (font resource + text operator + xref/EOF). Built by hand
    because pypdf can create pages but not draw text, and we want no network fixture."""
    stream = f"BT /F1 12 Tf 72 750 Td ({body}) Tj ET".encode("latin-1")
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]"
        b"/Resources<</Font<</F1 5 0 R>>>>/Contents 4 0 R>>",
        b"<</Length %d>>stream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj" % i + o + b"endobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


_TEXT_PDF = _text_pdf()


def _blank_pdf(pages: int = 1) -> bytes:
    """A page with NO /Font resource — what an image-only scan looks like structurally."""
    from pypdf import PdfWriter

    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def test_extracts_text_from_a_font_bearing_pdf():
    text = extract_pdf_text(_TEXT_PDF)
    assert text is not None
    assert "Foerderrichtlinie" in text and "30.06.2026" in text


def test_extraction_is_deterministic():
    # the whole design rests on this: same bytes → byte-identical text → stable signature.
    assert extract_pdf_text(_TEXT_PDF) == extract_pdf_text(_TEXT_PDF)


def test_image_only_scan_returns_none_structurally():
    # no /Font on any page → no extractable text is POSSIBLE, independent of any char threshold.
    assert extract_pdf_text(_blank_pdf()) is None


def test_corrupt_and_empty_return_none():
    assert extract_pdf_text(b"not a pdf at all") is None
    assert extract_pdf_text(b"") is None


def test_oversized_is_not_parsed(monkeypatch):
    monkeypatch.setattr("src.freshness.pdf_text.MAX_PDF_BYTES", 10)
    assert extract_pdf_text(_TEXT_PDF) is None   # bailed on size, never parsed


def test_below_char_threshold_returns_none(monkeypatch):
    # a font-bearing PDF whose text is too thin to be real content (broken CID encodings extract
    # a few stray glyphs) → treat as unreadable rather than diff noise.
    monkeypatch.setattr("src.freshness.pdf_text.MIN_CHARS_ABS", 10_000)
    assert extract_pdf_text(_TEXT_PDF) is None


@pytest.mark.parametrize("data", [_TEXT_PDF, _blank_pdf(), b"garbage"])
def test_never_raises(data):
    # the worker must never crash a sweep on a hostile file — every failure is a None.
    extract_pdf_text(data)
