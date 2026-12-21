"""Isolated wrapper around the ScrapeGraph (SGAI) Python SDK.

This is the ONLY module that talks to ``scrapegraph-py`` directly. Every other part
of the scraper goes through ``scrape_markdown()`` and ``extract()`` here, so if the
SDK changes, this is the single file to adjust.

Verified against ``scrapegraph-py==2.1.0``:
    client  = ScrapeGraphAI(api_key=...)            # reads SGAI_API_KEY if api_key=None
    scrape  = client.scrape(url, formats=[MarkdownFormatConfig()])
              -> ApiResult{status, data: ScrapeResponse{results, ...}, error}
              markdown lives at  data.results["markdown"]["data"][0]
    extract = client.extract(prompt, url=..., schema=<json-schema dict>|None)
              -> ApiResult{status, data: ExtractResponse{json_data, raw, ...}, error}

It exposes the two operations the agent needs:
    scrape_markdown(url)   -> the page as markdown
    extract(url, prompt)   -> server-side LLM extraction from the page
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_client: Any = None


def _get_client() -> Any:
    """Construct (once) and return the SGAI client. Reads SGAI_API_KEY from env."""
    global _client
    if _client is not None:
        return _client

    api_key = os.environ.get("SGAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "SGAI_API_KEY is not set — the scraper cannot reach ScrapeGraph."
        )

    from scrapegraph_py import ScrapeGraphAI

    _client = ScrapeGraphAI(api_key=api_key)
    return _client


def _unwrap(result: Any, op: str) -> Any:
    """Return ``result.data`` from an ApiResult, raising on an error status."""
    status = getattr(result, "status", None)
    if status == "error":
        raise RuntimeError(f"SGAI {op} error: {getattr(result, 'error', None)}")
    data = getattr(result, "data", None)
    if data is None:
        raise RuntimeError(f"SGAI {op} returned no data (status={status}).")
    return data


def scrape_markdown(url: str) -> str:
    """Fetch a page and return its markdown. Raw call — no throttle/retry here.

    Throttling, retries and size-guarding live in ``tools.py`` (the tool wrapper);
    this function performs one request and pulls the markdown string out.
    """
    from scrapegraph_py import MarkdownFormatConfig

    client = _get_client()
    logger.info("SGAI scrape (markdown): %s", url)
    data = _unwrap(client.scrape(url, formats=[MarkdownFormatConfig()]), "scrape")

    results = getattr(data, "results", None) or {}
    md = results.get("markdown") if isinstance(results, dict) else None
    if isinstance(md, dict):  # {"data": ["<markdown>"]}
        chunk = md.get("data")
        if isinstance(chunk, list) and chunk:
            return str(chunk[0])
        if isinstance(chunk, str):
            return chunk
    if isinstance(md, str):
        return md
    logger.warning("scrape_markdown: unexpected results shape for %s", url)
    return ""


def extract(
    url: str,
    prompt: str,
    schema: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Server-side structured extraction from a known URL.

    Used as the context-budget fallback for large pages / binding PDFs: extraction
    happens on SGAI's side, so the raw document never enters the agent's context.
    Returns ``{"data": <json_data or raw text>}``.
    """
    client = _get_client()
    logger.info("SGAI extract: %s", url)
    kwargs: Dict[str, Any] = {"url": url}
    if schema is not None:
        kwargs["schema"] = schema
    data = _unwrap(client.extract(prompt, **kwargs), "extract")

    json_data = getattr(data, "json_data", None)
    if json_data is not None:
        return {"data": json_data}
    return {"data": getattr(data, "raw", None) or ""}


__all__ = ["scrape_markdown", "extract"]
