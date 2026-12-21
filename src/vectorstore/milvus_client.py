import os
import time
import logging
from typing import Optional, List
from pymilvus import MilvusClient


logger = logging.getLogger(__name__)


def _candidate_uris(primary: Optional[str]) -> List[str]:
  """Build list of candidate URIs.

  Supports comma-separated MILVUS_URI. Adds fallbacks when running inside a container
  and only localhost was provided.
  """
  if primary is None:
    from src.config import get_settings
    settings = get_settings()
    raw = settings.milvus_uri
  else:
    raw = primary
  parts = [p.strip() for p in raw.split(",") if p.strip()]
  if not parts:
    parts = ["http://localhost:19530"]

  in_container = os.path.exists("/.dockerenv") or os.environ.get("RUNNING_IN_DOCKER") == "1"
  if in_container:
    augmented: List[str] = []
    saw_non_localhost = any("localhost" not in p and "127.0.0.1" not in p for p in parts)
    for p in parts:
      augmented.append(p)
      if p.startswith("http://localhost") or p.startswith("localhost") or p.startswith("127.0.0.1"):
        # host.docker.internal works on modern Docker Desktop (mac/win); may resolve on linux with host-gateway mapping
        augmented.append(p.replace("localhost", "host.docker.internal"))
    # Common service names in provided docker-compose
    if not saw_non_localhost:
      augmented.extend([
        "http://milvus-standalone:19530",
        "http://standalone:19530",
      ])
    # Preserve order uniqueness
    seen = set()
    uniq: List[str] = []
    for u in augmented:
      if u not in seen:
        uniq.append(u)
        seen.add(u)
    return uniq
  return parts


def get_milvus_client(
  uri: Optional[str] = None,
  token: Optional[str] = None,
  wait_ready: bool = True,
  retries: int = 10,
  backoff_sec: float = 1.0,
) -> MilvusClient:
  """Create a Milvus client; try multiple URIs if needed.

  Defaults to centralized settings when uri/token not provided:
    - MILVUS_URI: may be a single URI or comma-separated list. Default http://localhost:19530
    - MILVUS_TOKEN: auth token (default root:Milvus)
  """
  if token is None:
    from src.config import get_settings
    settings = get_settings()
    token = settings.milvus_token
  candidates = _candidate_uris(uri)
  last_err: Optional[Exception] = None
  for cand in candidates:
    try:
      logger.info("Attempting Milvus connection uri=%s", cand)
      client = MilvusClient(uri=cand, token=token)
      if wait_ready:
        for i in range(max(1, retries)):
          try:
            client.list_collections()
            logger.info("Milvus ready at %s", cand)
            return client
          except Exception as e:  # pragma: no cover
            last_err = e
            if i == retries - 1:
              raise
            time.sleep(backoff_sec)
      else:
        return client
    except Exception as e:  # pragma: no cover
      last_err = e
      logger.warning("Milvus connection failed for %s: %s", cand, e)
  # If we exhausted all
  if last_err:
    raise last_err
  # Fallback shouldn't happen; raise generic error
  raise RuntimeError("Failed to connect to Milvus; no candidates attempted")
