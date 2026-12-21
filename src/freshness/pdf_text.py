"""Deterministic PDF → text extraction for freshness fingerprinting (see
docs/freshness-detection.md).

A PDF's extracted text becomes its `last_content`, so the whole HTML machinery applies to PDFs:
line diffs, per-hunk Ignorieren/Übernehmen, suppression rules and the change-triage agent. The text
IS the change signature, which drives two hard constraints:

* **Deterministic only.** Same bytes must always yield byte-identical text — no LLM/heuristic
  parsers (LlamaParse & co.), whose output would re-flag every PDF on every sweep. `pypdf` is pinned
  EXACTLY in pyproject for the same reason: extraction output is part of the signature, so a version
  bump would re-flag every PDF at once (a deliberate „re-baseline all PDFs" event).
* **Best-effort with an explicit failure class.** What we can't read as text (scans, encrypted,
  corrupt, broken font encodings) returns None and the caller falls back to the byte hash, marked
  `method="pdf_bytes"` so the curator knows the system cannot say what changed.

Deliberately separate from `api/routers/attachments._extract_pdf`: that is best-effort text for LLM
context; this is a fingerprint with defined failure modes.
"""

from __future__ import annotations

import io
import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

# Don't stall a worker thread on a pathological file; byte-hash it instead.
MAX_PDF_BYTES = int(os.environ.get("FRESHNESS_PDF_MAX_BYTES", str(20 * 1024 * 1024)))
# Below this the „text" is noise (a cover page of a scan, or CID fonts without /ToUnicode that embed
# fonts yet extract nothing). Scaled per page so a long scan can't sneak through on a stray caption.
MIN_CHARS_ABS = int(os.environ.get("FRESHNESS_PDF_MIN_CHARS", "200"))
MIN_CHARS_PER_PAGE = int(os.environ.get("FRESHNESS_PDF_MIN_CHARS_PER_PAGE", "30"))


def _has_font(page) -> bool:
    """True if the page embeds at least one font. Extractable text REQUIRES a font resource, so
    this is a STRUCTURAL scan-detector — it doesn't guess from how much text came out."""
    try:
        res = page.get("/Resources") or {}
        return bool(res.get("/Font"))
    except Exception:  # noqa: BLE001 - a malformed resource dict is just „no readable font"
        return False


def extract_pdf_text(data: bytes) -> Optional[str]:
    """Normalized text of a PDF, or **None** when it can't be read as text (→ byte-hash fallback).

    Layered, structural first — the char threshold is the last net, not the primary test:
      1. oversized                → None (no parse attempt)
      2. unparseable / corrupt    → None
      3. encrypted                → None
      4. no /Font on ANY page     → image-only scan → None
      5. too little text          → broken font encoding → None
    """
    from src.freshness.worker import _finalize  # local: worker imports this module's caller chain

    if not data or len(data) > MAX_PDF_BYTES:
        return None
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return None
        pages = reader.pages
        if not pages or not any(_has_font(p) for p in pages):
            return None  # image-only scan: no font → no extractable text, whatever extract_text says
        text = "\n".join((p.extract_text() or "") for p in pages)
    except Exception as err:  # noqa: BLE001 - corrupt/unsupported → fall back to the byte hash
        logger.debug("pdf text extraction failed: %s", err)
        return None
    text = _finalize(text)
    if len(text.strip()) < max(MIN_CHARS_ABS, MIN_CHARS_PER_PAGE * len(pages)):
        return None
    return text
