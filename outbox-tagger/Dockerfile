FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH="/app:/app/src" \
    HF_HOME=/app/.cache/huggingface \
    TRANSFORMERS_CACHE=/app/.cache/huggingface

# Install Python deps for the tagger
COPY outbox-tagger/pyproject.toml ./pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-dev || uv sync --no-dev

# Pre-fetch the pinned GLiNER2 model into the image so cold-start does not
# pull ~800 MB on every container restart. Pin matches DEFAULT_MODEL_REVISION
# in outbox_worker/funding_extraction/config.py.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv run python -c "from huggingface_hub import snapshot_download; \
        snapshot_download('fastino/gliner2-base-v1', \
            revision='f5b2ecedebe4381b088c1cf276f5bf72a52cac54', \
            cache_dir='/app/.cache/huggingface')"

# Worker package + central settings module
COPY outbox-tagger/outbox_worker ./outbox_worker
COPY src ./src

# Non-root
RUN useradd -m appuser && chown -R appuser:appuser /app
USER appuser

CMD ["python", "-m", "outbox_worker.main"]
