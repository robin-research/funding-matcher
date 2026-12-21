#!/usr/bin/env bash
set -euo pipefail

# Usage (from repo root):
#   chmod +x ./scripts/dev_down.sh
#   ./scripts/dev_down.sh
#
# Requires: Docker, Docker Compose, Supabase CLI, uv (Python)

cyan()  { printf "\033[36m%s\033[0m\n" "$*"; }
green() { printf "\033[32m%s\033[0m\n" "$*"; }
red()   { printf "\033[31m%s\033[0m\n" "$*"; }
yellow() { printf "\033[33m%s\033[0m\n" "$*"; }

run() {
  cyan "› $*"
  bash -lc "$*"
}

try_run() {
  local description="${2:-$1}"
  cyan "› $description"
  set +e
  bash -lc "$1" &>/dev/null
  local code=$?
  set -e
  if [ $code -eq 0 ]; then
    green "  ✓ Success"
  else
    yellow "  ✗ Failed (exit code: $code) - continuing..."
  fi
}

section() {
  green "\n=== $* ==="
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

START_TS=$(date +%s)

# Check if anything is running (idempotency check)
section "Checking environment"

HAS_CONTAINERS=false

# Check for named container
CONTAINER_NAME="${CONTAINER_NAME:-robin-matcher-api}"
if docker ps -a --filter "name=^${CONTAINER_NAME}$" --format "{{.ID}}" 2>/dev/null | grep -q .; then
  HAS_CONTAINERS=true
fi

# Check for image-based containers
if docker ps -a --filter "ancestor=robin-matcher" --format "{{.ID}}" 2>/dev/null | grep -q .; then
  HAS_CONTAINERS=true
fi

# Check for compose containers
if docker ps -a --filter "name=outbox" --format "{{.ID}}" 2>/dev/null | grep -q .; then
  HAS_CONTAINERS=true
fi

# Check for runner pool containers
if docker ps -a --filter "label=cc.runner.pool" --format "{{.ID}}" 2>/dev/null | grep -q .; then
  HAS_CONTAINERS=true
fi

if [ "$HAS_CONTAINERS" = false ]; then
  green "✓ Environment is already clean - nothing to tear down"
  exit 0
fi

cyan "Found containers to clean up, proceeding..."

# 1. Stop and remove named API container
section "Stop named API container"
if docker ps -a --filter "name=^${CONTAINER_NAME}$" --format "{{.ID}}" 2>/dev/null | grep -q .; then
  try_run "docker rm -f $CONTAINER_NAME" "Removing $CONTAINER_NAME"
else
  printf "%s\n" "No named API container found; skipping."
fi

# 2. Stop app containers started from images (if any)
section "Stop app containers (by image)"
stop_by_ancestor() {
  local img="$1"
  local ids
  ids=$(docker ps -q --filter "ancestor=$img" 2>/dev/null || true)
  if [ -n "$ids" ]; then
    # Run stop per container to avoid newline splitting issues
    while IFS= read -r id; do
      if [ -n "$id" ]; then
        try_run "docker stop $id" "Stopping container from image '$img': $id"
      fi
    done <<< "$ids"
  else
    printf "%s\n" "No running containers found for image '$img'; skipping."
  fi
}

stop_by_ancestor "robin-matcher"
stop_by_ancestor "robin-matcher-code-runner"

# 3. Remove any stopped containers created from these images
section "Remove app containers (all states)"
rm_by_ancestor() {
  local img="$1"
  local ids
  ids=$(docker ps -a -q --filter "ancestor=$img" 2>/dev/null || true)
  if [ -n "$ids" ]; then
    # Run rm per container to avoid newline splitting issues
    while IFS= read -r id; do
      if [ -n "$id" ]; then
        try_run "docker rm -f $id" "Removing container from image '$img': $id"
      fi
    done <<< "$ids"
  else
    printf "%s\n" "No containers (any state) found for image '$img'; skipping."
  fi
}
rm_by_ancestor "robin-matcher"
rm_by_ancestor "robin-matcher-code-runner"

# 3.5. Remove runner pool containers (cc-runner-*)
section "Remove runner pool containers"
runner_ids=$(docker ps -a -q --filter "label=cc.runner.pool" 2>/dev/null || true)
if [ -n "$runner_ids" ]; then
  while IFS= read -r id; do
    if [ -n "$id" ]; then
      try_run "docker rm -f $id" "Removing runner container: $id"
    fi
  done <<< "$runner_ids"
else
  printf "%s\n" "No runner pool containers found; skipping."
fi

# 4. Bring down docker-compose stacks
section "Docker Compose down"
try_run "docker compose -f ./docker-compose.outbox-vectorstore.yaml down" "Stopping outbox-vectorstore"
try_run "docker compose -f ./docker-compose.outbox-codegen.yaml down" "Stopping outbox-codegen"
try_run "docker compose -f ./docker-compose.outbox-tagger.yaml down" "Stopping outbox-tagger"
try_run "docker compose -f ./docker-compose.attu.yaml down" "Stopping Attu"
try_run "docker compose -f ./docker-compose.milvus.yaml down" "Stopping Milvus"

# 5. Stop Supabase
section "Stop Supabase"
try_run "uv run -- supabase stop" "Stopping Supabase"

# 6. Remove images (best-effort)
section "Remove images"
try_run "docker rmi -f robin-matcher robin-matcher-code-runner" "Removing application images"

# 6.5. Stop and remove Web UI
section "Stop Web UI"
ui_container=$(docker ps -a --filter "name=robin-matcher-ui" --format "{{.ID}}" 2>/dev/null || true)
if [ -n "$ui_container" ]; then
  try_run "docker rm -f robin-matcher-ui" "Removing Web UI container"
  try_run "docker rmi -f robin-matcher-ui" "Removing Web UI image"
else
  printf "%s\n" "No Web UI container found; skipping."
fi

# 7. Delete volumes folder
section "Delete volumes folder"
if [ -d "volumes" ]; then
  cyan "› Removing 'volumes'..."
  if rm -rf volumes 2>/dev/null; then
    green "  ✓ Removed volumes folder"
  elif command -v sudo &>/dev/null && sudo rm -rf volumes 2>/dev/null; then
    green "  ✓ Removed volumes folder (with sudo)"
  else
    yellow "  ✗ Failed to remove volumes folder - continuing..."
  fi
else
  printf "%s\n" "No 'volumes' folder found; skipping."
fi

# 8. (Optional) Prune dangling resources (commented out by default)
# section "Optional prune"
# try_run "docker system prune -f" "Pruning dangling resources"

END_TS=$(date +%s)
ELAPSED=$(( END_TS - START_TS ))
MINUTES=$(awk -v s="$ELAPSED" 'BEGIN { printf "%.2f", s/60 }')
green "\n✓ Cleanup completed in ${MINUTES} min."
