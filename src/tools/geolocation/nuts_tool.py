import logging
from functools import lru_cache
from typing import Any, Mapping

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool

from src.tools.geolocation.opencage_nuts import get_details_for_query


@lru_cache(maxsize=512)
def _lookup_nuts(
    query: str,
    include: tuple[str, ...] | None,
    limit: int,
    allowed_nuts0: tuple[str, ...] | None,
) -> list[dict]:
    """Cached wrapper around get_details_for_query.

    Arguments are tuples (not lists) to satisfy lru_cache's hashability
    requirement. The cache is process-scoped and shared across all assistants.
    """
    return get_details_for_query(
        query,
        include=list(include) if include is not None else None,
        limit=limit,
        allowed_nuts0=list(allowed_nuts0) if allowed_nuts0 is not None else None,
    )


def make_nuts_tool(default_config: Mapping[str, Any] | None = None) -> BaseTool:
    """Build a `get_nuts_details` tool bound to an assistant's geolocation config.

    The config travels with the tool itself rather than through thread-local state:
    LangGraph's ToolNode executes tools on a worker thread, so a thread-local set in
    `call_model` was never visible to the tool (the `allowed_nuts0` filter was silently
    skipped). A per-run override can still be passed as `configurable.geolocation`.
    """
    default_config = dict(default_config or {})

    @tool
    def get_nuts_details(query: str, config: RunnableConfig) -> list[dict]:
        """Look up NUTS codes and region details for a location name.

        Returns a list of matching regions with their NUTS codes, names, and
        hierarchy. Use this to resolve geographic references (e.g. "Bavaria",
        "Catalonia", "Île-de-France") to NUTS code prefixes before processing.
        """
        try:
            override = ((config or {}).get("configurable") or {}).get("geolocation")
            geo = dict(override) if isinstance(override, Mapping) else default_config
            include = geo.get("include")
            try:
                limit = int(geo.get("limit", 3))
            except Exception:
                limit = 3
            allowed_nuts0 = geo.get("allowed_nuts0")

            include_key = tuple(include) if include is not None else None
            allowed_nuts0_key = tuple(allowed_nuts0) if allowed_nuts0 is not None else None

            return _lookup_nuts(query, include_key, limit, allowed_nuts0_key)
        except BaseException as e:  # noqa: BLE001 - opencage_nuts raises SystemExit on a missing key
            if isinstance(e, (KeyboardInterrupt, GeneratorExit)):
                raise
            logging.error(f"NUTS geolocation lookup failed for query '{query}': {e}")
            return []

    return get_nuts_details
