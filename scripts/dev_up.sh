#!/usr/bin/env bash
set -euo pipefail

# Usage (from repo root):
#   chmod +x ./scripts/dev_up.sh
#   ./scripts/dev_up.sh
#
# Requires: Docker, Docker Compose, Supabase CLI, uv (Python)
# Secrets are read from .env (see .env.example).

cyan()  { printf "\033[36m%s\033[0m\n" "$*"; }
green() { printf "\033[32m%s\033[0m\n" "$*"; }
red()   { printf "\033[31m%s\033[0m\n" "$*"; }
yellow() { printf "\033[33m%s\033[0m\n" "$*"; }

run() {
  cyan "› $*"
  bash -lc "$*"
}

section() {
  green "\n=== $* ==="
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

# Load .env file if it exists
if [ -f ".env" ]; then
  cyan "Loading .env file..."
  set -a  # Automatically export all variables
  # shellcheck disable=SC1091
  source .env
  set +a
fi

START_TS=$(date +%s)

trap 'red "\nERROR: script aborted"; exit 1' ERR

# Prerequisites check
section "Prerequisites check"

# Check Docker is running
cyan "Checking Docker..."
if ! docker ps &>/dev/null; then
  red "Docker is not running or accessible. Please start Docker and try again."
  exit 1
fi
green "  ✓ Docker is running"

# Secrets: a .env file (loaded above and exported to the commands below)
cyan "Checking secrets..."
SECRETS=""
if [ -f ".env" ]; then
  green "  ✓ Using .env"
else
  red "No .env file found. Run 'cp .env.example .env' and fill in your API keys."
  exit 1
fi

# Check port 8030 is available
cyan "Checking port 8030..."
if command -v lsof &>/dev/null; then
  if lsof -Pi :8030 -sTCP:LISTEN -t &>/dev/null; then
    yellow "  ⚠ Port 8030 is in use, will attempt to clean up old containers"
  else
    green "  ✓ Port 8030 is available"
  fi
elif command -v netstat &>/dev/null; then
  if netstat -an | grep -q ":8030.*LISTEN"; then
    yellow "  ⚠ Port 8030 is in use, will attempt to clean up old containers"
  else
    green "  ✓ Port 8030 is available"
  fi
else
  yellow "  ℹ Cannot check port availability (lsof/netstat not found)"
fi

# 0. Delete volumes folder
section "0. Delete volumes folder"
if [ -d "volumes" ]; then
  cyan "Removing 'volumes'..."
  if rm -rf volumes 2>/dev/null; then
    green "  ✓ Removed volumes folder"
  elif command -v sudo &>/dev/null && sudo rm -rf volumes 2>/dev/null; then
    green "  ✓ Removed volumes folder (with sudo)"
  else
    yellow "  ⚠ Could not fully remove volumes folder - continuing..."
  fi
else
  printf "%s\n" "No 'volumes' folder found; skipping."
fi

# 1. Start Supabase
section "Start Supabase"
run "$SECRETS uv run -- supabase start"

# 2. Reset Supabase DB
section "Reset Supabase DB"
run "$SECRETS uv run -- supabase db reset"

# 2.5 Detect Supabase network and set target URL if available
section "Detect Supabase network"
# Try to read project_id from supabase/config.toml (fallback to directory name)
PROJECT_ID="$(awk -F'=' '/^project_id/ {gsub(/[ "\r]/, "", $2); print $2}' supabase/config.toml 2>/dev/null || basename "$REPO_ROOT")"
if [ -z "$PROJECT_ID" ]; then PROJECT_ID="robin-funding-matcher"; fi
cyan "Using project ID: $PROJECT_ID"
KONG_CONTAINER="supabase_kong_${PROJECT_ID}"
SUPABASE_NET="$(docker inspect "$KONG_CONTAINER" --format '{{range $k,$v := .NetworkSettings.Networks}}{{println $k}}{{end}}' 2>/dev/null | head -n1 || true)"
if [ -n "$SUPABASE_NET" ]; then
  green "  ✓ Found Supabase network: $SUPABASE_NET"
  SB_TARGET_URL="http://kong:8000"
  COMPOSE_SB_ENV_PREFIX="env SUPABASE_URL=\"$SB_TARGET_URL\""
  DOCKER_SB_URL_ARG="-e SUPABASE_URL=\"$SB_TARGET_URL\""
else
  yellow "  ℹ Supabase network not detected; workers will use host.docker.internal"
  SB_TARGET_URL=""
  COMPOSE_SB_ENV_PREFIX=""
  DOCKER_SB_URL_ARG="-e SUPABASE_URL"
fi

# 3. Start Milvus
section "Start Milvus"
run "docker compose -f docker-compose.milvus.yaml up -d"

# 3.5. Start Attu (Milvus GUI)
section "Start Attu"
run "docker compose -f docker-compose.attu.yaml up -d"

# 4. Start outbox-vectorstore
section "Start outbox-vectorstore"
if [ -n "$COMPOSE_SB_ENV_PREFIX" ]; then
  run "$SECRETS $COMPOSE_SB_ENV_PREFIX docker compose -f ./docker-compose.outbox-vectorstore.yaml up -d --build"
else
  run "$SECRETS docker compose -f ./docker-compose.outbox-vectorstore.yaml up -d --build"
fi

# 4.5 Connect outbox-vectorstore to Supabase network if available
if [ -n "$SUPABASE_NET" ]; then
  cyan "Connecting outbox-vectorstore to Supabase network..."
  if docker network connect "$SUPABASE_NET" outbox-vectorstore 2>/dev/null; then
    green "  ✓ Connected outbox-vectorstore"
  fi
fi

# 5. Start outbox-codegen
section "Start outbox-codegen"
if [ -n "$COMPOSE_SB_ENV_PREFIX" ]; then
  run "$SECRETS $COMPOSE_SB_ENV_PREFIX docker compose -f ./docker-compose.outbox-codegen.yaml up -d --build"
else
  run "$SECRETS docker compose -f ./docker-compose.outbox-codegen.yaml up -d --build"
fi

# 5.5 Connect outbox-codegen to Supabase network if available
if [ -n "$SUPABASE_NET" ]; then
  cyan "Connecting outbox-codegen to Supabase network..."
  if docker network connect "$SUPABASE_NET" outbox-codegen 2>/dev/null; then
    green "  ✓ Connected outbox-codegen"
  fi
fi

# 5b. Start outbox-tagger (GLiNER NER + classification)
section "Start outbox-tagger"
if [ -n "$COMPOSE_SB_ENV_PREFIX" ]; then
  run "$SECRETS $COMPOSE_SB_ENV_PREFIX docker compose -f ./docker-compose.outbox-tagger.yaml up -d --build"
else
  run "$SECRETS docker compose -f ./docker-compose.outbox-tagger.yaml up -d --build"
fi

if [ -n "$SUPABASE_NET" ]; then
  cyan "Connecting outbox-tagger to Supabase network..."
  if docker network connect "$SUPABASE_NET" outbox-tagger 2>/dev/null; then
    green "  ✓ Connected outbox-tagger"
  fi
fi

# 6. Build robin-matcher-code-runner
section "Build code-runner image"
run "docker build -f code-runner/Dockerfile -t robin-matcher-code-runner ."

# 7. Build robin-matcher
section "Build app image"
run "docker build -f Dockerfile -t robin-matcher ."

# 8. Prepare API container
section "Prepare API container"
CONTAINER_NAME="${CONTAINER_NAME:-robin-matcher-api}"

# If a container with the same name exists, remove it to avoid name conflicts
if docker ps -a --filter "name=^${CONTAINER_NAME}$" --format "{{.ID}}" | grep -q .; then
  yellow "Removing existing container: $CONTAINER_NAME"
  run "docker rm -f $CONTAINER_NAME"
  green "  ✓ Removed old container"
else
  printf "%s\n" "No existing container to remove"
fi

# 9. Run robin-matcher
section "Run robin-matcher"
OS_NAME="$(uname -s || true)"
GROUP_ADD_OPT=""
if [[ "$OS_NAME" == MINGW* || "$OS_NAME" == MSYS* || "$OS_NAME" == CYGWIN* ]]; then
  # Running under Git Bash on Windows: prevent MSYS path conversion and use UNC path for Docker socket
  export MSYS_NO_PATHCONV=1
  export MSYS2_ARG_CONV_EXCL="*"
  DOCKER_SOCK_MOUNT="//var/run/docker.sock:/var/run/docker.sock"
else
  DOCKER_SOCK="${DOCKER_SOCK:-/var/run/docker.sock}"
  if [ ! -S "$DOCKER_SOCK" ]; then
    yellow "Warning: Docker socket not found at $DOCKER_SOCK; attempting default /var/run/docker.sock"
    DOCKER_SOCK="/var/run/docker.sock"
  fi
  DOCKER_SOCK_MOUNT="$DOCKER_SOCK:/var/run/docker.sock"
  # Attempt to add the host socket group to the container for permission access
  SOCK_GID="$(stat -c '%g' "$DOCKER_SOCK" 2>/dev/null || true)"
  if [ -n "$SOCK_GID" ]; then
    GROUP_ADD_OPT="--group-add $SOCK_GID"
  fi
fi

run "$SECRETS docker run -d \
  --network=robin-milvus \
  --add-host=host.docker.internal:host-gateway \
  -p 8030:8000 \
  -e DOCKER_HOST=unix:///var/run/docker.sock \
  -e API_BASE_PATH \
  -e MILVUS_URI=http://robin-milvus-standalone:19530 \
  $DOCKER_SB_URL_ARG \
  -e SUPABASE_SERVICE_ROLE_KEY \
  -e COHERE_API_KEY \
  -e OPENAI_API_KEY \
  -e OPENROUTER_API_KEY \
  -e LANGSMITH_API_KEY \
  -e LANGSMITH_TRACING \
  -e LANGSMITH_PROJECT \
  -e LANGSMITH_ENDPOINT \
  -e OPENCAGE_API_KEY \
  -v $DOCKER_SOCK_MOUNT \
  $GROUP_ADD_OPT \
  --name $CONTAINER_NAME \
  robin-matcher"

# 9.5 Connect app container to Supabase network if available
if [ -n "$SUPABASE_NET" ]; then
  cyan "Connecting API container to Supabase network..."
  if docker network connect "$SUPABASE_NET" "$CONTAINER_NAME" 2>/dev/null; then
    green "  ✓ Connected API container"
  fi
fi

# 9.6 Start scrape-worker (funding-program scraper). Reuses the robin-matcher
# image built above, so it starts after the app image exists. No --build.
section "Start scrape-worker"
if [ -n "$COMPOSE_SB_ENV_PREFIX" ]; then
  run "$SECRETS $COMPOSE_SB_ENV_PREFIX docker compose -f ./docker-compose.scrape-worker.yaml up -d"
else
  run "$SECRETS docker compose -f ./docker-compose.scrape-worker.yaml up -d"
fi
if [ -n "$SUPABASE_NET" ]; then
  cyan "Connecting scrape-worker to Supabase network..."
  if docker network connect "$SUPABASE_NET" scrape-worker 2>/dev/null; then
    green "  ✓ Connected scrape-worker"
  fi
fi

# 9.7 Start freshness-worker (source change detection -> funding_programs.is_obsolete).
# Reuses the robin-matcher image; no --build. Free HTTP only (no SGAI/LLM).
section "Start freshness-worker"
if [ -n "$COMPOSE_SB_ENV_PREFIX" ]; then
  run "$SECRETS $COMPOSE_SB_ENV_PREFIX docker compose -f ./docker-compose.freshness-worker.yaml up -d"
else
  run "$SECRETS docker compose -f ./docker-compose.freshness-worker.yaml up -d"
fi
if [ -n "$SUPABASE_NET" ]; then
  cyan "Connecting freshness-worker to Supabase network..."
  if docker network connect "$SUPABASE_NET" freshness-worker 2>/dev/null; then
    green "  ✓ Connected freshness-worker"
  fi
fi

# 10. Start Web UI
section "Start Web UI"

# Check if port 3030 is available
cyan "Checking port 3030..."
if lsof -Pi :3030 -sTCP:LISTEN -t >/dev/null 2>&1 ; then
  yellow "  ⚠ Port 3030 is already in use. Skipping UI startup."
else
  # Build UI image
  cyan "Building web-ui image..."
  API_URL="${VITE_API_BASE_URL:-http://localhost:8030}"
  cyan "  Using API URL: $API_URL"
  if docker build -f web-ui/Dockerfile --build-arg VITE_API_BASE_URL="$API_URL" -t robin-matcher-ui ./web-ui ; then
    # Start UI container
    cyan "Starting UI container on port 3030..."
    if docker run -d \
      --name robin-matcher-ui \
      -p 3030:3000 \
      robin-matcher-ui ; then
      green "  ✓ Web UI started successfully"
    else
      yellow "  ⚠ Failed to start UI container"
    fi
  else
    yellow "  ⚠ Failed to build UI image"
  fi
fi

END_TS=$(date +%s)
ELAPSED=$(( END_TS - START_TS ))
MINUTES=$(awk -v s="$ELAPSED" 'BEGIN { printf "%.2f", s/60 }')
green "\n✓ All steps completed successfully in ${MINUTES} min."
echo ""
cyan "Services available at:"
echo "  Web UI:          http://localhost:3030"
echo "  API:             http://localhost:8030/docs"
echo "  Health check:    http://localhost:8030/health"
echo "  Attu (Milvus):   http://localhost:8001"
echo "  Milvus Web UI:   http://localhost:9092/webui/"
echo "  Milvus Health:   http://localhost:9092/healthz"
echo "  MinIO Console:   http://localhost:9011 (minioadmin / minioadmin)"
