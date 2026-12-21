import json
import csv
import os
import sys
from typing import Any, Dict, Optional, Iterable

try:
    from opencage.geocoder import OpenCageGeocode
except ImportError as e:
    raise SystemExit(
        "Missing dependency: opencage. Install with: uv add opencage (or pip install opencage)"
    ) from e


def _get_api_key() -> str:
    from src.config import get_settings
    settings = get_settings()
    key = settings.opencage_api_key
    if not key:
        raise SystemExit(
            "OPENCAGE_API_KEY is not set. Get a key from https://opencagedata.com, then set it in your env."
        )
    return key


def _extract_nuts(annotations: Dict[str, Any]) -> Optional[Dict[str, Dict[str, str]]]:
    """
    Extract NUTS codes from OpenCage annotations.

    Expected structure (may vary by country):
    annotations["NUTS"]["NUTS0"|"NUTS1"|"NUTS2"|"NUTS3"] = {"code": "DE300", "name": "Berlin"}
    """
    if not annotations:
        return None
    nuts = annotations.get("NUTS") or annotations.get("nuts")
    if not isinstance(nuts, dict):
        return None

    out: Dict[str, Dict[str, str]] = {}
    for level in ("NUTS0", "NUTS1", "NUTS2", "NUTS3"):
        node = nuts.get(level)
        if isinstance(node, dict):
            code = node.get("code")
            name = node.get("name")
            if code or name:
                out[level] = {k: v for k, v in {"code": code, "name": name}.items() if v}
    return out or None


def _extract_address(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract a concise address summary from an OpenCage result."""
    if not result:
        return None
    formatted = result.get("formatted")
    components = result.get("components", {}) or {}
    geometry = result.get("geometry", {}) or {}

    # keep a compact, commonly useful subset of components
    # extended with ISO codes and useful OpenCage-specific fields for verification
    keys = (
        # core address parts
        "house_number",
        "road",
        "neighbourhood",
        "suburb",
        "city",
        "city_district",
        "town",
        "village",
        "county",
        "state",
        "state_code",
        "postcode",
        "country",
        "country_code",
        # context/metadata
        # "continent",
        # "political_union",
        # "office",
        # ISO codes
        # "ISO_3166-1_alpha-2",
        # "ISO_3166-1_alpha-3",
        # "ISO_3166-2",
        # opencage-internal helpers (useful for debugging correctness)
        # "_category",
        # "_normalized_city",
        # "_type",
    )
    comp_out = {k: components.get(k) for k in keys if components.get(k)}
    geom_out = {k: geometry.get(k) for k in ("lat", "lng") if geometry.get(k) is not None}

    out: Dict[str, Any] = {}
    if formatted:
        out["formatted"] = formatted
    if comp_out:
        out["components"] = comp_out
    if geom_out:
        out["geometry"] = geom_out
    return out or None


def _filter_address(addr: Optional[Dict[str, Any]], include: set[str]) -> Optional[Dict[str, Any]]:
    """
    Filter the address dict to only include requested pieces.

    include may contain: 'address' (formatted), 'components', 'geometry'.
    Default recommended include = {'address'}.
    """
    if not addr:
        return addr
    filtered: Dict[str, Any] = {}
    if 'address' in include and 'formatted' in addr:
        filtered['formatted'] = addr['formatted']
    if 'components' in include and 'components' in addr:
        filtered['components'] = addr['components']
    if 'geometry' in include and 'geometry' in addr:
        filtered['geometry'] = addr['geometry']
    return filtered or None


def _normalize_include(include: Optional[object]) -> set[str]:
    """Normalize include specification to a set of {'address','components','geometry'}.

    - None -> {'address'} (default: formatted only)
    - str -> comma-split and lowercased
    - list/tuple/set of strings -> flattened and lowercased
    Unknown tokens are ignored.
    """
    allowed = {"address", "components", "geometry"}
    if include is None:
        return {"address"}
    items: list[str] = []
    if isinstance(include, str):
        items = [p.strip() for p in include.split(",")]
    elif isinstance(include, (list, tuple, set)):
        for it in include:
            if isinstance(it, str):
                items.extend([p.strip() for p in it.split(",")])
    # else: unknown type -> default
    chosen = {p.lower() for p in items if p and p.strip()}
    normalized = {p for p in chosen if p in allowed}
    return normalized or {"address"}


def _normalize_allowed_nuts0(allowed: Optional[object]) -> set[str]:
    """Normalize allowed NUTS0 codes to an uppercase set.

    Accepts: str (comma-separated), list/tuple/set of strings, or None.
    Returns an empty set when nothing valid is provided.
    """
    if allowed is None:
        return set()
    items: list[str] = []
    if isinstance(allowed, str):
        items = [p.strip() for p in allowed.split(",")]
    elif isinstance(allowed, (list, tuple, set)):
        for it in allowed:
            if isinstance(it, str):
                items.extend([p.strip() for p in it.split(",")])
    return {p.upper() for p in items if p and p.strip()}


def _default_names_path() -> str:
    """Default path for the local NUTS names CSV mapping.

    Prefer a bundled authoritative file if present (e.g., NUTS_AT_2024.csv),
    otherwise fall back to a generic placeholder name.
    """
    here = os.path.dirname(__file__)
    candidates = [
        os.path.join(here, "data", "NUTS_AT_2024.csv"),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[-1]


def _load_nuts_names(csv_path: Optional[str] = None) -> Dict[str, str]:
    """
    Load a mapping of NUTS_CODE -> DISPLAY_NAME from a CSV file.

    Expected columns (case-insensitive):
    - NUTS_ID: the code
    - NAME_LATN or NAME_LATIN: latinized name
    - NUTS_NAME: native/original name

    Display name rule:
    - If NAME_LATN == NUTS_NAME (after stripping), use NAME_LATN
    - If they differ and both exist, use "NAME_LATN (NUTS_NAME)"
    - Else, fall back to whichever is present; if neither, keep existing mapping value or empty
    """
    path = csv_path or _default_names_path()
    mapping: Dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            sample = f.read(4096)
            f.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample)
            except csv.Error:
                dialect = csv.excel
            reader = csv.DictReader(f, dialect=dialect)
            # Build a case-insensitive row accessor
            for row in reader:
                row_upper = {k.upper(): v for k, v in row.items()}
                code = (row_upper.get("NUTS_ID") or row_upper.get("CODE") or "").strip()
                name_native = (row_upper.get("NUTS_NAME") or row_upper.get("NAME") or "").strip()
                name_latin = (row_upper.get("NAME_LATN") or row_upper.get("NAME_LATIN") or "").strip()
                if not code:
                    continue
                display = ""
                if name_latin and name_native:
                    if name_latin.strip() == name_native.strip():
                        display = name_latin
                    else:
                        display = f"{name_latin} ({name_native})"
                else:
                    display = name_latin or name_native or mapping.get(code) or ""
                mapping[code] = display
    except FileNotFoundError:
        print(
            f"[opencage_nuts] NUTS names CSV not found at '{path}'. "
            "Place a file at the default path (e.g., data/NUTS_AT_2024.csv).",
            file=sys.stderr,
        )
    except Exception as e:
        print(f"[opencage_nuts] Failed to load NUTS names from '{path}': {e}", file=sys.stderr)
    return mapping


def _enrich_names(nuts: Optional[Dict[str, Dict[str, str]]], names: Dict[str, str]) -> Optional[Dict[str, Dict[str, str]]]:
    """Set 'name' fields for any NUTS level using the provided mapping.

    This overrides any existing 'name' with the CSV-derived display rule
    (latin name, and if different, native name in parentheses).
    """
    if not nuts or not names:
        return nuts
    for level, obj in nuts.items():
        code = (obj or {}).get("code")
        if code:
            name = names.get(code)
            if name is not None:
                obj["name"] = name
    return nuts


def get_nuts_for_query(query: str) -> Optional[Dict[str, Dict[str, str]]]:
    """Geocode a free-text query and return NUTS levels if available."""
    geocoder = OpenCageGeocode(_get_api_key())
    results = geocoder.geocode(query, no_annotations=0, limit=1, language="en")
    if not results:
        return None
    annotations = results[0].get("annotations", {})
    return _extract_nuts(annotations)


def get_nuts_for_coords(lat: float, lng: float) -> Optional[Dict[str, Dict[str, str]]]:
    """Reverse geocode coordinates and return NUTS levels if available."""
    geocoder = OpenCageGeocode(_get_api_key())
    results = geocoder.reverse_geocode(lat, lng, no_annotations=0, limit=1, language="en")
    if not results:
        return None
    annotations = results[0].get("annotations", {})
    return _extract_nuts(annotations)


def get_details_for_query(
    query: str,
    include: Optional[object] = None,
    limit: int = 1,
    allowed_nuts0: Optional[object] = None,
) -> list[Dict[str, Any]]:
    """Geocode a free-text query and return up to 'limit' results.

    Each result item contains {'nuts': {...}, 'address': {...}}.
    include controls which address parts are included: 'address', 'components', 'geometry'.
    Default is {'address'} (formatted string only).
    """
    geocoder = OpenCageGeocode(_get_api_key())
    limit = max(1, int(limit))
    raw_results = geocoder.geocode(query, no_annotations=0, limit=limit, language="en") or []
    include_set = _normalize_include(include)
    allowed_set = _normalize_allowed_nuts0(allowed_nuts0)
    names_map = _load_nuts_names()

    items: list[Dict[str, Any]] = []
    for r in raw_results:
        nuts = _extract_nuts((r or {}).get("annotations", {}) or {})
        nuts = _enrich_names(nuts, names_map)
        addr = _extract_address(r or {})
        addr = _filter_address(addr, include_set)
        # Apply NUTS0 filtering if requested
        if allowed_set:
            nuts0_code = None
            if isinstance(nuts, dict):
                node0 = nuts.get("NUTS0") or {}
                nuts0_code = (node0.get("code") or "").upper()
            if not nuts0_code or nuts0_code not in allowed_set:
                continue
        items.append({"nuts": nuts, "address": addr})
    return items


def get_details_for_coords(
    lat: float,
    lng: float,
    include: Optional[object] = None,
    limit: int = 1,
    allowed_nuts0: Optional[object] = None,
) -> list[Dict[str, Any]]:
    """Reverse geocode and return up to 'limit' results.

    Each result item contains {'nuts': {...}, 'address': {...}}.
    include controls which address parts are included: 'address', 'components', 'geometry'.
    Default is {'address'} (formatted string only).
    """
    geocoder = OpenCageGeocode(_get_api_key())
    limit = max(1, int(limit))
    raw_results = geocoder.reverse_geocode(lat, lng, no_annotations=0, limit=limit, language="en") or []
    include_set = _normalize_include(include)
    allowed_set = _normalize_allowed_nuts0(allowed_nuts0)
    names_map = _load_nuts_names()

    items: list[Dict[str, Any]] = []
    for r in raw_results:
        nuts = _extract_nuts((r or {}).get("annotations", {}) or {})
        nuts = _enrich_names(nuts, names_map)
        addr = _extract_address(r or {})
        addr = _filter_address(addr, include_set)
        # Apply NUTS0 filtering if requested
        if allowed_set:
            nuts0_code = None
            if isinstance(nuts, dict):
                node0 = nuts.get("NUTS0") or {}
                nuts0_code = (node0.get("code") or "").upper()
            if not nuts0_code or nuts0_code not in allowed_set:
                continue
        items.append({"nuts": nuts, "address": addr})
    return items


def filter_queries_by_nuts0(
    queries: Iterable[str],
    allowed_nuts0: Optional[object],
    *,
    include: Optional[object] = None,
    limit: int = 1,
) -> list[str]:
    """Return only those input queries for which at least one geocoding result
    has a NUTS0 code in the allowed list.

    This is a convenience wrapper over get_details_for_query with allowed_nuts0 filtering.
    """
    if not queries:
        return []
    kept: list[str] = []
    for q in queries:
        results = get_details_for_query(q, include=include, limit=limit, allowed_nuts0=allowed_nuts0)
        if results:
            kept.append(q)
    return kept


def main() -> int:
    """Run a minimal demo without CLI arguments.

    This module is primarily intended to be imported. When executed directly,
    it performs a simple geocode demo and prints JSON to stdout.
    """
    try:
        # Demo: fetch top-1 result for a sample query. Adjust as needed.
        payload: list[Dict[str, Any]] = get_details_for_query(
            "Marienplatz",
            include=None,  # default: formatted address only
            limit=3,
            allowed_nuts0=["DE"],  # demo: keep only if in AT or DE
        )
    except SystemExit as e:
        # Bubble up configuration errors (e.g., missing OPENCAGE_API_KEY) as a message
        print(str(e), file=sys.stderr)
        return 1

    print("\n\n".join(json.dumps(item, ensure_ascii=False) for item in payload))

    return 0


if __name__ == "__main__":
    sys.exit(main())
