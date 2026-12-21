import re
import asyncio
import time
import logging
from typing import Dict, Any, List, Tuple
from datetime import datetime, timezone
from pathlib import Path

import yaml
import httpx

from supabase import Client, create_client

# NOTE: This package expects your app code to provide an adapter for:
#  - get_embedder() that returns an object with .embed(list[str]) -> list[list[float]] and .dim
#  - get_vector_store() that returns an object with .upsert(ids, texts, dense_vectors) and .client.delete(...)
# To make this repo standalone, we use simple env switches and basic HTTP Milvus client in your app.

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

HERE = Path(__file__).parent
CONFIG_PATH = HERE / "config.yaml"

EVENT_INSERT = "insert"
EVENT_UPDATE = "update"
EVENT_DELETE = "delete"


def load_config() -> Dict[str, Any]:
    if CONFIG_PATH.exists():
        with CONFIG_PATH.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
            return data if isinstance(data, dict) else {}
    return {}


def _resolve_supabase(cfg: Dict[str, Any]) -> Tuple[str, str]:
    from src.config import get_settings
    settings = get_settings()
    cfg_sb = (cfg.get("supabase") or {}) if isinstance(cfg, dict) else {}
    url = cfg_sb.get("url") or settings.supabase_url
    key = cfg_sb.get("service_role_key") or settings.supabase_service_role_key
    return url, key


def get_client(cfg: Dict[str, Any]) -> Client:
    url, key = _resolve_supabase(cfg)
    return create_client(url, key)


def wait_for_supabase(url: str, timeout_seconds: float = 60.0) -> None:
    """Wait until the Supabase gateway is reachable over HTTP.

    This helps when running in Docker behind a dev proxy or when the Supabase
    stack is still starting up. It retries with small backoff until reachable
    or the timeout elapses.
    """
    started = time.time()
    deadline = started + timeout_seconds
    attempt = 0
    last_err: Exception | None = None
    # Probe the root path which doesn't require auth
    probe_url = url.rstrip("/") + "/"
    while time.time() < deadline:
        attempt += 1
        try:
            with httpx.Client(timeout=httpx.Timeout(3.0, connect=3.0)) as client:
                resp = client.get(probe_url)
                if resp.status_code < 500:
                    logger.info("Supabase reachable at %s (attempt %d)", url, attempt)
                    return
        except Exception as e:  # noqa: BLE001
            last_err = e
        sleep_for = min(1.0 * attempt, 5.0)
        time.sleep(sleep_for)
    if last_err:
        logger.warning("Supabase not reachable after %.1fs at %s: last error: %s", timeout_seconds, url, last_err)
    else:
        logger.warning("Supabase not reachable after %.1fs at %s", timeout_seconds, url)


# Simple hook points; override via environment imports if needed.
# `name` is embedded too (highly discriminative); `description` is section-filtered
# (see _thematic_sections) so only thematic content is vectorized.
_DEF_BUILD_TEXT_FIELDS = ["name", "description"]

# Program-description sections (the scraper's controlled `##` heading vocabulary)
# that carry THEMATIC signal for semantic retrieval. Hard-constraint / operational
# sections — Geltungsbereich, Förderhöhe, Voraussetzungen, Frist, Antragstellung,
# Kontakt, Sonstiges — are enforced by the eligibility check, not retrieval, and
# would only dilute the embedding (and eat the embedder's ~512-token budget), so
# they are dropped. Lowercased for case-insensitive matching.
_EMBED_SECTIONS = {
    "kurzbeschreibung",
    "ziele",
    "wer wird gefördert",
    "was wird gefördert",
    "förderlinien",
}

# Matches `## Heading` lines only (not `### sub-headings`, which stay inside their
# parent section's slice).
_HEADING_RE = re.compile(r"^[ \t]{0,3}##[ \t]+(.+?)[ \t]*$", re.MULTILINE)


def _thematic_sections(description: str) -> str:
    """Keep only the thematic `##` sections of a structured description.

    Returns the whitelisted sections (heading + body, including any `###`
    sub-sections). Falls back to the full text when no `##` headings are present
    — e.g. legacy/plain descriptions or programs loaded from a spreadsheet — so those
    are embedded unchanged.
    """
    headings = list(_HEADING_RE.finditer(description))
    if not headings:
        return description.strip()
    kept: List[str] = []
    for i, h in enumerate(headings):
        title = h.group(1).strip().lower().rstrip(":")
        if title in _EMBED_SECTIONS:
            end = headings[i + 1].start() if i + 1 < len(headings) else len(description)
            kept.append(description[h.start():end].strip())
    return "\n\n".join(kept).strip() or description.strip()


def build_text(payload: Dict[str, Any]) -> str:
    parts: List[str] = []
    for k in _DEF_BUILD_TEXT_FIELDS:
        v = str(payload.get(k, "") or "").strip()
        if not v:
            continue
        if k == "description":
            v = _thematic_sections(v)
        if v:
            parts.append(v)
    return "\n\n".join(parts)


def _get_or_create_store(stores_cache: Dict[str, Any], ProgramVectorStore, embedder, dataset: str):
    if dataset not in stores_cache:
        collection = f"programs_{dataset}"
        logger.info("Creating store for collection '%s'", collection)
        stores_cache[dataset] = ProgramVectorStore(embedder=embedder, collection=collection)
    return stores_cache[dataset]


def process_events(
    events: List[Dict[str, Any]],
    stores_cache: Dict[str, Any],
    ProgramVectorStore,
    embedder,
    sb: Client,
) -> None:
    # Group upserts by dataset so each collection is updated in one batch.
    upserts_by_dataset: Dict[str, Tuple[List[str], List[str]]] = {}

    for evt in events:
        event_type = evt.get("event_type")
        payload = evt.get("payload") or {}
        aggregate_id = str(evt.get("aggregate_id"))
        dataset = str(payload.get("dataset") or "default")

        # A hidden program stays in Postgres (and in the admin panel) but must not be
        # retrievable, so its vector is removed rather than refreshed. Un-hiding fires another
        # update event, which re-indexes it. The read path filters on `hidden` as well, so
        # correctness does not depend on this — it just stops hidden programs from occupying
        # retrieval slots and from costing an embedding call.
        if event_type in (EVENT_INSERT, EVENT_UPDATE) and payload.get("hidden"):
            try:
                store = _get_or_create_store(stores_cache, ProgramVectorStore, embedder, dataset)
                store.client.delete(collection_name=store.collection, ids=[aggregate_id])
                logger.info("Hidden program id=%s removed from collection '%s'",
                            aggregate_id, store.collection)
            except Exception:
                logger.exception("Failed to remove hidden id=%s from vectorstore", aggregate_id)
        elif event_type in (EVENT_INSERT, EVENT_UPDATE):
            text = build_text(payload)
            ids_list, texts_list = upserts_by_dataset.setdefault(dataset, ([], []))
            ids_list.append(aggregate_id)
            texts_list.append(text)
        elif event_type == EVENT_DELETE:
            try:
                store = _get_or_create_store(stores_cache, ProgramVectorStore, embedder, dataset)
                store.client.delete(collection_name=store.collection, ids=[aggregate_id])
                logger.info("Deleted id=%s from collection '%s'", aggregate_id, store.collection)
            except Exception:
                logger.exception("Failed to delete id=%s from vectorstore", aggregate_id)
        else:
            logger.warning("Unknown event_type=%s id=%s", event_type, aggregate_id)

    for dataset, (upsert_ids, upsert_texts) in upserts_by_dataset.items():
        if not upsert_ids:
            continue
        store = _get_or_create_store(stores_cache, ProgramVectorStore, embedder, dataset)
        dense = asyncio.run(embedder.aembed_documents(upsert_texts))
        store.upsert(ids=upsert_ids, texts=upsert_texts, dense_vectors=dense)
        logger.info("Upserted %d items into collection '%s'", len(upsert_ids), store.collection)

    ids = [e["id"] for e in events]
    if ids:
        now_ts = datetime.now(timezone.utc).isoformat()
        sb.table("funding_program_outbox").update({"processed_at": now_ts, "error": None}).in_("id", ids).execute()


def get_embedder_and_store_class(cfg: Dict[str, Any]):
    from src.config import get_settings
    settings = get_settings()

    cfg_embedder = cfg.get("embedder_path")
    cfg_store = cfg.get("store_path")
    embedder_path = cfg_embedder or settings.outbox_embedder
    store_path = cfg_store or settings.outbox_store

    def _import(path: str):
        pkg, cls = path.rsplit(".", 1)
        module = __import__(pkg, fromlist=[cls])
        return getattr(module, cls)

    Embedder = _import(embedder_path)
    ProgramVectorStore = _import(store_path)

    embedder = Embedder()
    return embedder, ProgramVectorStore


def main() -> None:
    from src.config import get_settings
    settings = get_settings()

    logging.basicConfig(level=settings.log_level)
    cfg = load_config()
    # override text fields if provided
    global _DEF_BUILD_TEXT_FIELDS
    fields = cfg.get("build_text_fields")
    if isinstance(fields, list) and all(isinstance(x, str) for x in fields):
        _DEF_BUILD_TEXT_FIELDS = fields

    # Resolve and wait for Supabase before creating the client
    sb_url, sb_key = _resolve_supabase(cfg)
    logger.info("Using SUPABASE_URL=%s", sb_url)
    wait_for_supabase(sb_url, timeout_seconds=settings.supabase_wait_timeout)
    sb = create_client(sb_url, sb_key)
    embedder, ProgramVectorStore = get_embedder_and_store_class(cfg)
    stores_cache: Dict[str, Any] = {}

    poll_interval = float(cfg.get("poll_interval") or settings.outbox_poll_interval)
    batch_size = int(cfg.get("batch_size") or settings.outbox_batch_size)

    logger.info("Starting outbox worker loop…")
    while True:
        try:
            res = sb.rpc("claim_funding_program_outbox", {"p_limit": batch_size}).execute()
            events = (res.data or []) if hasattr(res, "data") else []
            if events:
                logger.info("Claimed %d events", len(events))
                process_events(events, stores_cache, ProgramVectorStore, embedder, sb)
            else:
                time.sleep(poll_interval)
        except Exception as e:
            logger.exception("Worker loop error: %s", e)
            # Exponential backoff up to 30s
            time.sleep(min(poll_interval * 2, 30))


if __name__ == "__main__":
    main()
