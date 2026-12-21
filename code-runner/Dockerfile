FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
	UV_LINK_MODE=copy \
	PATH="/app/.venv/bin:$PATH" \
	PYTHONUNBUFFERED=1 \
	PYTHONDONTWRITEBYTECODE=1 \
	PYTHONPATH="/app:/app/src"

# Install dependencies into a virtual environment using uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

# Install deps for the worker only (use the worker's pyproject)
COPY code-runner/pyproject.toml ./pyproject.toml
RUN uv sync --locked --no-dev || uv sync --no-dev

# Copy worker package and application modules needed for dynamic import
COPY code-runner/runtime_worker ./runtime_worker
# Use canonical shared models
COPY models ./models
COPY src ./src

# Create a non-root user for extra safety
RUN useradd -m workeruser
USER workeruser

CMD ["python", "-m", "runtime_worker.main"]