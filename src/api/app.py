from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.middleware.cors import CORSMiddleware
from .routers.matching import router as matching_router
from .routers.project import router as project_router
from .routers.programs import router as programs_router
from .routers.attachments import router as attachments_router
from .routers.advisor import router as advisor_router
from .routers.ingest import router as ingest_router
from src.config import get_settings


# Get settings and configure logging
settings = get_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level),
    format="%(asctime)s - %(levelname)s - %(message)s"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: pool initialization happens lazily on first request
    yield
    # Shutdown: cleanup all pool containers (only if the pool was ever initialized)
    from src.runner.pool import _pool
    if _pool is not None:
        _pool.cleanup()


"""
FastAPI application

Note on OpenAPI/Swagger docs:
Some recent combinations of FastAPI/Starlette serve the OpenAPI schema with
the vendor media type "application/vnd.oai.openapi+json". In certain client
environments (or with strict Accept headers), this can cause a 406 Not
Acceptable when the Swagger UI tries to fetch /openapi.json.

To avoid that, we disable the auto-registered OpenAPI/docs routes and add
explicit JSONResponse-based endpoints for the schema and Swagger UI.
"""

# Use centralized settings for base path
# (already validated in Settings class)
_env_base_path = settings.api_base_path

# Disable built-in docs/openapi routes; we'll provide explicit JSON-based ones
app = FastAPI(
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    root_path=_env_base_path or "",
)


# CORS: allow browser apps hosted on other origins to call this API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Mount routers
app.include_router(matching_router)
app.include_router(project_router)
app.include_router(programs_router)
app.include_router(attachments_router)
app.include_router(advisor_router)
app.include_router(ingest_router)


@app.get("/health", tags=["ops"], summary="Health check")
async def health():
    return {"status": "ok"}


def _with_servers(base_path: str | None):
    """Return OpenAPI schema optionally annotated with servers -> [{url: base_path}].

    This ensures Swagger UI "Try it out" respects a deployment subpath.
    """
    schema = app.openapi()
    # Only add servers if we actually have a non-root base path
    if base_path and base_path != "/":
        # Copy-on-write to avoid mutating a cached schema in place across requests
        # (FastAPI caches app.openapi())
        schema = {**schema, "servers": [{"url": base_path}]}
    return schema


# Explicit OpenAPI JSON (forces application/json, avoids 406 with strict Accept)
@app.get("/openapi.json", include_in_schema=False)
def openapi_json():
    return JSONResponse(_with_servers(_env_base_path or None))


# Swagger UI served manually and pointed at our JSON OpenAPI endpoint
# Use a relative URL for openapi_url so it works when the app is served under a
# subpath (e.g., /funding-matcher) behind a reverse proxy.
@app.get("/docs", include_in_schema=False)
def swagger_ui():
    return get_swagger_ui_html(openapi_url="openapi.json", title="API Docs")
