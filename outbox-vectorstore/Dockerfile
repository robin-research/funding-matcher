FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH="/app:/app/src"

# Install deps for the worker only (use the worker's pyproject)
COPY outbox-vectorstore/pyproject.toml ./pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=outbox-vectorstore/pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev || uv sync --no-dev

# Copy worker package and application modules needed for dynamic import
COPY outbox-vectorstore/outbox_worker ./outbox_worker
COPY src ./src

# Non-root
RUN useradd -m appuser
USER appuser

# Default envs (no secrets)
ENV MILVUS_URI="http://milvus-standalone:19530"

CMD ["python", "-m", "outbox_worker.main"]
