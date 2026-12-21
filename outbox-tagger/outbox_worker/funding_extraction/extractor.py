"""FundingExtractor: structured tag extraction from German funding descriptions.

Designed for use as a long-running worker (load model once, extract many).
See docs/program-tagging.md for the integration design.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import yaml
from gliner2 import GLiNER2
from langchain_text_splitters import RecursiveCharacterTextSplitter

from .config import (
    DEFAULT_BODY_TOKEN_BUDGET,
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_MODEL_NAME,
    DEFAULT_MODEL_REVISION,
    DEFAULT_TAXONOMY_PATH,
    SCHEMA_VERSION,
)
from .contract import (
    ClassificationLabel,
    EntitySpan,
    FundingExtractionResult,
    FundingTags,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

def chunk_body_with_offsets(
    body: str,
    tokenizer,
    max_tokens: int,
    overlap_tokens: int = 0,
) -> list[tuple[int, str]]:
    """Split body into chunks at sentence/paragraph boundaries with exact offsets.

    Returns (char_start_in_body, chunk_text) tuples. Uses LangChain's
    RecursiveCharacterTextSplitter with a token-counting length function and
    `add_start_index=True`.

    Keep `overlap_tokens=0`: LangChain's `add_start_index` uses a unit-
    mismatched hint in its `find()` call. With overlap=0 the hint reduces to
    `previous_chunk_len` (chars), which is always correct.
    """
    if len(tokenizer.encode(body, add_special_tokens=False)) <= max_tokens:
        return [(0, body)]

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=max_tokens,
        chunk_overlap=overlap_tokens,
        length_function=lambda s: len(tokenizer.encode(s, add_special_tokens=False)),
        separators=["\n\n", "\n", ". ", " ", ""],
        add_start_index=True,
    )
    docs = splitter.create_documents([body])
    return [(d.metadata["start_index"], d.page_content) for d in docs]


def merge_chunk_results(chunk_results: list[tuple[int, dict]]) -> dict:
    """Merge per-chunk results back into a single program-level result.

    NER: union of unique (label, start, end, text) spans with offsets remapped
         to the original body. Same span detected in multiple chunks collapses,
         keeping max confidence. Sorted by start per label.
    Multi-label classification: union of labels firing in any chunk, max
         confidence per label, sorted descending.
    Single-label classification: pick the highest-confidence label.
    """
    merged: dict[str, Any] = {"entities": {}}

    seen_spans: dict[tuple, dict] = {}
    for char_offset, r in chunk_results:
        for label, hits in r.get("entities", {}).items():
            for h in hits:
                if not isinstance(h, dict):
                    continue
                text = h.get("text", "")
                if not text:
                    continue
                start = (h.get("start") or 0) + char_offset
                end = (h.get("end") or 0) + char_offset
                conf = h.get("confidence", 1.0) or 1.0
                key = (label, start, end, text)
                if key not in seen_spans or seen_spans[key]["confidence"] < conf:
                    seen_spans[key] = {
                        "text": text,
                        "confidence": conf,
                        "start": start,
                        "end": end,
                    }
    for (label, _, _, _), span in seen_spans.items():
        merged["entities"].setdefault(label, []).append(span)
    for label in merged["entities"]:
        merged["entities"][label].sort(key=lambda s: s["start"])

    cls_task_names: set[str] = set()
    for _, r in chunk_results:
        for k in r:
            if k != "entities":
                cls_task_names.add(k)

    for task_name in cls_task_names:
        label_to_max: dict[str, float] = {}
        single_best: tuple[str, float] | None = None
        is_multi = False
        for _, r in chunk_results:
            val = r.get(task_name)
            if val is None:
                continue
            if isinstance(val, list):
                is_multi = True
                for item in val:
                    if not isinstance(item, dict):
                        continue
                    lbl = item.get("label")
                    c = item.get("confidence", 0.0) or 0.0
                    if lbl and (lbl not in label_to_max or label_to_max[lbl] < c):
                        label_to_max[lbl] = c
            elif isinstance(val, dict):
                lbl = val.get("label")
                c = val.get("confidence", 0.0) or 0.0
                if lbl and (single_best is None or single_best[1] < c):
                    single_best = (lbl, c)

        if is_multi:
            merged[task_name] = sorted(
                [{"label": lbl, "confidence": c} for lbl, c in label_to_max.items()],
                key=lambda x: -x["confidence"],
            )
        elif single_best is not None:
            merged[task_name] = {"label": single_best[0], "confidence": single_best[1]}

    return merged


# ---------------------------------------------------------------------------
# FundingExtractor
# ---------------------------------------------------------------------------

class FundingExtractor:
    """Load the GLiNER2 model once, extract from many programs sequentially."""

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_MODEL_NAME,
        model_revision: str = DEFAULT_MODEL_REVISION,
        taxonomy_path: Path | str | None = None,
        body_token_budget: int = DEFAULT_BODY_TOKEN_BUDGET,
        chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
    ) -> None:
        self._model_name = model_name
        self._model_revision = model_revision
        self._body_token_budget = body_token_budget
        self._chunk_overlap = chunk_overlap

        logger.info(
            "loading_model name=%s revision=%s",
            model_name, model_revision[:12],
        )
        t0 = time.perf_counter()
        self._extractor = GLiNER2.from_pretrained(model_name, revision=model_revision)
        logger.info("model_loaded latency_ms=%.0f", (time.perf_counter() - t0) * 1000)

        self._tokenizer = self._extractor.processor.tokenizer

        path = Path(taxonomy_path) if taxonomy_path else DEFAULT_TAXONOMY_PATH
        self._taxonomy = yaml.safe_load(path.read_text(encoding="utf-8"))
        logger.info(
            "taxonomy_loaded path=%s entities=%d classifications=%d",
            path,
            len(self._taxonomy.get("entities", {})),
            len(self._taxonomy.get("classifications", {})),
        )

        self._schema = self._build_schema()

    def _build_schema(self):
        entities_dict: dict[str, dict] = {}
        for name, cfg in self._taxonomy.get("entities", {}).items():
            entities_dict[name] = {
                "description": cfg["description"],
                "dtype": cfg.get("dtype", "list"),
                "threshold": cfg.get("threshold", 0.5),
            }
        schema = self._extractor.create_schema().entities(entities_dict)
        for task_name, cfg in self._taxonomy.get("classifications", {}).items():
            kwargs = {"description": cfg.get("description")}
            if "multi_label" in cfg:
                kwargs["multi_label"] = cfg["multi_label"]
            if "cls_threshold" in cfg:
                kwargs["cls_threshold"] = cfg["cls_threshold"]
            schema = schema.classification(task_name, cfg["labels"], **kwargs)
        return schema

    def extract(
        self,
        title: str,
        body: str,
        url: str | None = None,
        threshold: float = 0.5,
    ) -> FundingExtractionResult:
        """Extract structured tags from one program."""
        n_tokens = len(self._tokenizer.encode(body, add_special_tokens=False))
        t0 = time.perf_counter()

        if n_tokens <= self._body_token_budget:
            raw = self._extractor.extract(
                body, self._schema,
                threshold=threshold,
                include_confidence=True,
                include_spans=True,
            )
            n_chunks = 1
        else:
            chunks = chunk_body_with_offsets(
                body, self._tokenizer, self._body_token_budget, self._chunk_overlap,
            )
            chunk_results: list[tuple[int, dict]] = []
            for char_start, chunk_text in chunks:
                r = self._extractor.extract(
                    chunk_text, self._schema,
                    threshold=threshold,
                    include_confidence=True,
                    include_spans=True,
                )
                chunk_results.append((char_start, r))
            raw = merge_chunk_results(chunk_results)
            n_chunks = len(chunks)

        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "extract_done title=%r tokens=%d chunks=%d latency_ms=%.0f",
            title, n_tokens, n_chunks, latency_ms,
        )

        return self._build_result(
            title=title, body=body, url=url, raw=raw,
            n_chunks=n_chunks, n_tokens=n_tokens, latency_ms=latency_ms,
        )

    def _build_result(
        self,
        *,
        title: str,
        body: str,
        url: str | None,
        raw: dict,
        n_chunks: int,
        n_tokens: int,
        latency_ms: float,
    ) -> FundingExtractionResult:
        tags = FundingTags()
        ner_fields = {"funding_amount", "important_dates",
                      "target_region", "eligible_applicant"}
        cls_fields = {"theme"}

        for label, hits in raw.get("entities", {}).items():
            if label not in ner_fields:
                continue
            target = getattr(tags, label)
            for h in hits:
                if not isinstance(h, dict):
                    continue
                text = h.get("text", "").strip()
                if not text:
                    continue
                target.append(EntitySpan(
                    text=text,
                    confidence=round(h.get("confidence", 1.0) or 1.0, 3),
                    start=int(h.get("start") or 0),
                    end=int(h.get("end") or 0),
                ))

        for task_name in cls_fields:
            if task_name not in raw:
                continue
            val = raw[task_name]
            target = getattr(tags, task_name)
            if isinstance(val, list):
                for item in val:
                    if not isinstance(item, dict):
                        continue
                    lbl = item.get("label", "")
                    if not lbl:
                        continue
                    target.append(ClassificationLabel(
                        label=lbl,
                        confidence=round(item.get("confidence", 1.0) or 1.0, 3),
                    ))
            elif isinstance(val, dict):
                lbl = val.get("label", "")
                if lbl:
                    target.append(ClassificationLabel(
                        label=lbl,
                        confidence=round(val.get("confidence", 1.0) or 1.0, 3),
                    ))

        return FundingExtractionResult(
            schema_version=SCHEMA_VERSION,
            title=title,
            body=body,
            url=url,
            tags=tags,
            metadata={
                "n_chunks": n_chunks,
                "n_body_tokens": n_tokens,
                "latency_ms": round(latency_ms, 1),
                "model_name": self._model_name,
                "model_revision": self._model_revision,
            },
        )
