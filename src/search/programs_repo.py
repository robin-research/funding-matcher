from __future__ import annotations

from typing import Dict, Iterable, List
from uuid import UUID
import logging

logger = logging.getLogger(__name__)


async def search_programs_by_name(
    q: str,
    dataset: str = "default",
    limit: int = 10,
) -> List[dict]:
    """Search funding programs by name substring within a dataset.

    Returns a compact list `[{id, name}]` ordered by name, suitable for the
    advisor's @-mention autocomplete dropdown. Empty `q` returns the first
    `limit` programs in the dataset so the dropdown is non-empty on first
    focus.
    """
    from src.config import get_settings

    settings = get_settings()
    try:
        from supabase import create_client  # type: ignore
    except Exception:
        logger.exception("programs_repo: supabase client import failed")
        return []

    sb = create_client(settings.supabase_url, settings.supabase_service_role_key)
    # `hidden` programs are kept and curated but never served (see the visibility migration).
    query = (
        sb.table("funding_programs").select("id,name,organization")
        .eq("dataset", dataset).eq("hidden", False)
    )
    q = (q or "").strip()
    if q:
        # ilike with %q% — supabase-py escapes the value, so the % wildcards
        # are interpreted by Postgres, not injected user-controlled.
        query = query.ilike("name", f"%{q}%")
    try:
        resp = query.order("name").limit(limit).execute()
    except Exception:
        logger.exception(
            "programs_repo.search_programs_by_name: query failed (q=%r dataset=%s)",
            q, dataset,
        )
        return []

    rows = getattr(resp, "data", None) or []
    out: List[dict] = []
    for r in rows:
        rid = r.get("id")
        name = r.get("name") or ""
        if rid and name:
            out.append({
                "id": str(rid),
                "name": name,
                "organization": r.get("organization") or "",
            })
    return out


async def fetch_program_listings_by_ids(ids: Iterable[UUID]) -> Dict[UUID, dict]:
    """Fetch funding program listings by UUID ids using Supabase python client (chunked).

    Mirrors the working pattern in `fetch_programs_from_supabase` (chunked .in_ queries)
    but selects the extended fields needed for `FundingProgramListing`.

    Returns: dict[UUID, {name, organization, url, description, tags, themes}]
    """
    from src.config import get_settings

    ids = list(ids)
    logger.debug(
        "programs_repo.fetch_program_listings_by_ids: %d id(s); sample=%s",
        len(ids), [str(i) for i in ids[:5]]
    )

    settings = get_settings()
    supabase_url = settings.supabase_url
    supabase_key = settings.supabase_service_role_key

    try:
        from supabase import create_client  # type: ignore
    except Exception:
        logger.exception("programs_repo: supabase client import failed")
        return {}

    sb = create_client(supabase_url, supabase_key)
    fields = "id,name,organization,url,description,tags,themes"

    result: Dict[UUID, dict] = {}

    if ids:
        CHUNK = settings.supabase_fetch_chunk_size
        logger.debug("programs_repo: fetching %d id(s) in chunks of %d", len(ids), CHUNK)
        for i in range(0, len(ids), CHUNK):
            chunk = ids[i:i+CHUNK]
            try:
                resp = (
                    sb.table("funding_programs")
                    .select(fields)
                    .in_("id", [str(x) for x in chunk])
                    # THE authoritative visibility filter for search: this is the matching
                    # flow's hydration step (Milvus returns ids, this turns them into results).
                    # Milvus can still hold a vector for a just-hidden program — the outbox
                    # worker removes it asynchronously — so a hidden program is excluded here
                    # regardless of what the index contains.
                    .eq("hidden", False)
                    .execute()
                )
            except Exception:
                logger.exception("programs_repo: chunk query failed (offset %d)", i)
                continue
            rows = (getattr(resp, "data", None) or [])
            logger.debug("programs_repo: chunk %d returned %d row(s)", i//CHUNK, len(rows))
            for r in rows:
                try:
                    rid = UUID(str(r.get("id")))
                except Exception:
                    logger.warning("programs_repo: skipping row with invalid id=%s", r.get("id"))
                    continue
                result[rid] = {
                    "name": r.get("name", ""),
                    "organization": r.get("organization", ""),
                    "url": r.get("url", ""),
                    "description": r.get("description", ""),
                    "tags": r.get("tags"),
                    "themes": r.get("themes"),
                }
    else:
        PAGE = 1000
        start = 0
        logger.debug("programs_repo: paginating ALL funding_programs in pages of %d", PAGE)
        while True:
            try:
                resp = (
                    sb.table("funding_programs")
                    .select(fields)
                    .range(start, start + PAGE - 1)
                    .execute()
                )
            except Exception:
                logger.exception("programs_repo: pagination query failed at offset %d", start)
                break
            rows = (getattr(resp, "data", None) or [])
            if not rows:
                break
            logger.debug("programs_repo: fetched %d row(s) [offset=%d]", len(rows), start)
            for r in rows:
                try:
                    rid = UUID(str(r.get("id")))
                except Exception:
                    logger.warning("programs_repo: skipping row with invalid id=%s", r.get("id"))
                    continue
                result[rid] = {
                    "name": r.get("name", ""),
                    "organization": r.get("organization", ""),
                    "url": r.get("url", ""),
                    "description": r.get("description", ""),
                    "tags": r.get("tags"),
                    "themes": r.get("themes"),
                }
            if len(rows) < PAGE:
                break
            start += PAGE

    logger.debug("programs_repo: final mapping size=%d", len(result))
    return result


async def fetch_program_details_by_ids(ids: Iterable[UUID]) -> Dict[UUID, dict]:
    """Fetch full funding program details by UUID ids using Supabase python client.

    Similar to fetch_program_listings_by_ids but returns all fields including created_at.
    Useful for detail endpoints where complete program information is needed.

    Returns: dict[UUID, {id, created_at, name, organization, url, description, tags, themes}]
    """
    from src.config import get_settings

    ids = list(ids)
    logger.debug(
        "programs_repo.fetch_program_details_by_ids: %d id(s); sample=%s",
        len(ids), [str(i) for i in ids[:5]]
    )

    settings = get_settings()
    supabase_url = settings.supabase_url
    supabase_key = settings.supabase_service_role_key

    try:
        from supabase import create_client  # type: ignore
    except Exception:
        logger.exception("programs_repo: supabase client import failed")
        return {}

    sb = create_client(supabase_url, supabase_key)
    fields = "id,created_at,name,organization,url,description,tags,themes,source_meta"

    result: Dict[UUID, dict] = {}

    if not ids:
        logger.warning("programs_repo.fetch_program_details_by_ids: empty id list")
        return result

    CHUNK = settings.supabase_fetch_chunk_size
    logger.debug("programs_repo: fetching %d id(s) in chunks of %d", len(ids), CHUNK)

    for i in range(0, len(ids), CHUNK):
        chunk = ids[i:i+CHUNK]
        try:
            resp = (
                sb.table("funding_programs")
                .select(fields)
                .in_("id", [str(x) for x in chunk])
                # Authoritative visibility filter. Retrieval hands us ids from Milvus, which can
                # still hold a vector for a just-hidden program (the outbox worker removes it
                # asynchronously) — filtering here means a hidden program is never served,
                # whatever the index happens to contain.
                .eq("hidden", False)
                .execute()
            )
        except Exception:
            logger.exception("programs_repo: chunk query failed (offset %d)", i)
            continue

        rows = (getattr(resp, "data", None) or [])
        logger.debug("programs_repo: chunk %d returned %d row(s)", i//CHUNK, len(rows))

        for r in rows:
            try:
                rid = UUID(str(r.get("id")))
            except Exception:
                logger.warning("programs_repo: skipping row with invalid id=%s", r.get("id"))
                continue

            result[rid] = {
                "id": rid,
                "created_at": r.get("created_at"),
                "name": r.get("name", ""),
                "organization": r.get("organization", ""),
                "url": r.get("url", ""),
                "description": r.get("description"),
                "tags": r.get("tags"),
                "themes": r.get("themes"),
                "source_meta": r.get("source_meta"),
            }

    logger.debug("programs_repo: final mapping size=%d", len(result))
    return result
