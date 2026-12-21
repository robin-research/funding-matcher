from __future__ import annotations

import io
import re
from typing import Iterable, Optional

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

router = APIRouter(prefix="/attachments", tags=["attachments"])

MAX_CHARS = 10_000
MIN_CHARS = 50

SUPPORTED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}


class ParseFileResponse(BaseModel):
    text: str
    char_count: int
    filename: str


class AttachmentItem(BaseModel):
    """One uploaded document carried alongside a request.

    Shared by `/project/extract`, `/matching/search`, and `/advisor/sessions`
    so the entire chain (extractor, retriever, advisor) sees the same set of
    documents the user attached on step 1.
    """

    filename: str = Field(..., description="Original filename (used for labeling).")
    text: str = Field(..., description="Parsed plain-text content of the file.")


def build_context_text(
    project_text: Optional[str],
    attachments: Optional[Iterable[AttachmentItem]] = None,
) -> str:
    """Combine the project description with attached documents.

    Each attachment is wrapped as `<ANHANG datei="…">…</ANHANG>` and joined
    after the project text with a blank line between blocks. Empty pieces
    are skipped, so callers can pass through whatever they have without
    pre-filtering. Used by the extract and search endpoints to feed the
    LLM/retriever a unified single-string context.
    """
    parts: list[str] = []
    pt = (project_text or "").strip()
    if pt:
        parts.append(pt)
    for att in attachments or []:
        text = (att.text or "").strip()
        if not text:
            continue
        parts.append(f'<ANHANG datei="{att.filename}">\n{text}\n</ANHANG>')
    return "\n\n".join(parts)


def _extract_pdf(content_bytes: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content_bytes))
    parts = [page.extract_text() or "" for page in reader.pages]
    return "\n\n".join(p for p in parts if p.strip())


def _extract_docx(content_bytes: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(content_bytes))
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    return "\n\n".join(paragraphs)


@router.post(
    "/parse",
    response_model=ParseFileResponse,
    summary="Parse a document file and return its text content",
)
async def parse_file(file: UploadFile = File(...)) -> ParseFileResponse:
    filename = file.filename or ""
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""

    if ext not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise HTTPException(
            status_code=400,
            detail=f"Dateityp nicht unterstützt. Unterstützte Formate: {supported}.",
        )

    content_bytes = await file.read()

    if ext in (".txt", ".md"):
        try:
            text = content_bytes.decode("utf-8")
        except UnicodeDecodeError:
            text = content_bytes.decode("latin-1")
    elif ext == ".pdf":
        text = _extract_pdf(content_bytes)
        if not text.strip():
            raise HTTPException(
                status_code=400,
                detail=(
                    "Aus dieser PDF konnte kein Text extrahiert werden. "
                    "Möglicherweise handelt es sich um eine gescannte Bilddatei. "
                    "Bitte laden Sie eine textbasierte PDF hoch oder kopieren Sie den Text manuell."
                ),
            )
    elif ext == ".docx":
        text = _extract_docx(content_bytes)

    # Collapse runs of 3+ blank lines into 2
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    char_count = len(text)

    if char_count < MIN_CHARS:
        raise HTTPException(
            status_code=400,
            detail="Das Dokument enthält zu wenig Text, um nützlich zu sein.",
        )

    if char_count > MAX_CHARS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Das Dokument ist zu lang ({char_count:,} Zeichen). "
                f"Maximal sind {MAX_CHARS:,} Zeichen erlaubt (~4 Seiten). "
                "Bitte laden Sie eine Zusammenfassung oder Kurzfassung hoch."
            ),
        )

    return ParseFileResponse(text=text, char_count=char_count, filename=filename)
