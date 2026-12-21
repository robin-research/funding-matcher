FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app

RUN apt-get update && apt-get install -y curl && \
    curl -fL "https://download.docker.com/linux/static/stable/x86_64/docker-26.1.4.tgz" \
    | tar -xz --strip-components=1 -C /usr/local/bin docker/docker && \
    rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
	UV_LINK_MODE=copy \
	PATH="/app/.venv/bin:$PATH" \
	PYTHONUNBUFFERED=1 \
	PYTHONDONTWRITEBYTECODE=1 \
	PYTHONPATH="/app:/app/src"

# Install deps for the worker only (use the worker's pyproject)
COPY outbox-codegen/pyproject.toml ./pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
	--mount=type=bind,source=outbox-codegen/pyproject.toml,target=pyproject.toml \
	uv sync --locked --no-dev || uv sync --no-dev

# Copy worker package and application modules needed for dynamic import
COPY outbox-codegen/outbox_worker ./outbox_worker
COPY src ./src
# Include shared Pydantic models used by the formalizer graph
COPY models ./models

CMD ["python", "-m", "outbox_worker.main"]
