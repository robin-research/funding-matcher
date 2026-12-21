# Requires: Docker, Docker Compose, Supabase CLI, uv (Python)
# Usage (from repo root):
#   powershell -ExecutionPolicy Bypass -File .\scripts\dev_down.ps1

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Continue' # Best-effort cleanup; don't abort on first error

function Run {
    param(
        [Parameter(Mandatory=$true)][string]$Cmd,
        [string]$Description
    )
    if ($Description) {
        Write-Host "› $Description" -ForegroundColor Cyan
    } else {
        Write-Host "› $Cmd" -ForegroundColor Cyan
    }
    & cmd.exe /c $Cmd 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  ✓ Success" -ForegroundColor Green
    } else {
        Write-Host "  ✗ Failed (exit code: $LASTEXITCODE) - continuing..." -ForegroundColor Yellow
    }
}

function Section {
    param([string]$Title)
    Write-Host "`n=== $Title ===" -ForegroundColor Green
}

# Ensure we run from repo root
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
Set-Location $RepoRoot

$sw = [System.Diagnostics.Stopwatch]::StartNew()

try {
    # Check if anything is running (idempotency check)
    Section "Checking environment"

    $hasContainers = $false

    # Check for named container
    $namedContainer = docker ps -a --filter "name=robin-matcher-api" --format "{{.ID}}" 2>$null
    if ($namedContainer) {
        $hasContainers = $true
    }

    # Check for image-based containers
    $imageContainers = docker ps -a --filter "ancestor=robin-matcher" --format "{{.ID}}" 2>$null
    if ($imageContainers) {
        $hasContainers = $true
    }

    # Check for compose containers
    $composeContainers = docker ps -a --filter "name=outbox" --format "{{.ID}}" 2>$null
    if ($composeContainers) {
        $hasContainers = $true
    }

    # Check for runner pool containers
    $runnerContainers = docker ps -a --filter "label=cc.runner.pool" --format "{{.ID}}" 2>$null
    if ($runnerContainers) {
        $hasContainers = $true
    }

    if (-not $hasContainers) {
        Write-Host "✓ Environment is already clean - nothing to tear down" -ForegroundColor Green
        exit 0
    }

    Write-Host "Found containers to clean up, proceeding..." -ForegroundColor Cyan

    # 1. Stop and remove named API container
    Section "Stop named API container"
    $namedContainer = docker ps -a --filter "name=robin-matcher-api" --format "{{.ID}}" 2>$null
    if ($namedContainer) {
        Run "docker rm -f robin-matcher-api" -Description "Removing robin-matcher-api"
    } else {
        Write-Host "No named API container found; skipping." -ForegroundColor DarkGray
    }

    # 2. Stop app containers started from images (if any)
    Section "Stop app containers (by image)"
    $images = @("robin-matcher", "robin-matcher-code-runner")
    foreach ($img in $images) {
        $ids = @(docker ps -q --filter "ancestor=$img" 2>$null)
        if ($ids.Count -gt 0) {
            foreach ($id in $ids) {
                if ($id) {
                    Run "docker stop $id" -Description "Stopping container from image '$img': $id"
                }
            }
        } else {
            Write-Host "No running containers found for image '$img'; skipping." -ForegroundColor DarkGray
        }
    }

    # 3. Remove any containers (stopped or running) created from those images
    Section "Remove app containers (all states)"
    foreach ($img in $images) {
        $allIds = @(docker ps -a -q --filter "ancestor=$img" 2>$null)
        if ($allIds.Count -gt 0) {
            foreach ($id in $allIds) {
                if ($id) {
                    Run "docker rm -f $id" -Description "Removing container from image '$img': $id"
                }
            }
        } else {
            Write-Host "No containers (any state) found for image '$img'; skipping." -ForegroundColor DarkGray
        }
    }

    # 3.5. Remove runner pool containers (cc-runner-*)
    Section "Remove runner pool containers"
    $runnerIds = @(docker ps -a -q --filter "label=cc.runner.pool" 2>$null)
    if ($runnerIds.Count -gt 0) {
        foreach ($id in $runnerIds) {
            if ($id) {
                Run "docker rm -f $id" -Description "Removing runner container: $id"
            }
        }
    } else {
        Write-Host "No runner pool containers found; skipping." -ForegroundColor DarkGray
    }

    # 4. Bring down docker-compose stacks
    Section "Docker Compose down"
    Run "docker compose -f .\docker-compose.outbox-vectorstore.yaml down" -Description "Stopping outbox-vectorstore"
    Run "docker compose -f .\docker-compose.outbox-codegen.yaml down" -Description "Stopping outbox-codegen"
    Run "docker compose -f .\docker-compose.outbox-tagger.yaml down" -Description "Stopping outbox-tagger"
    Run "docker compose -f .\docker-compose.attu.yaml down" -Description "Stopping Attu"
    Run "docker compose -f .\docker-compose.milvus.yaml down" -Description "Stopping Milvus"

    # 5. Stop Supabase
    Section "Stop Supabase"
    Run "uv run -- supabase stop" -Description "Stopping Supabase"

    # 6. Remove images (best-effort)
    Section "Remove images"
    Run "docker rmi -f robin-matcher robin-matcher-code-runner" -Description "Removing application images"

    # 6.5. Stop and remove Web UI
    Section "Stop Web UI"
    $uiContainer = docker ps -a --filter "name=robin-matcher-ui" --format "{{.ID}}" 2>$null
    if ($uiContainer) {
        Run "docker rm -f robin-matcher-ui" -Description "Removing Web UI container"
        Run "docker rmi -f robin-matcher-ui" -Description "Removing Web UI image"
    } else {
        Write-Host "No Web UI container found; skipping." -ForegroundColor DarkGray
    }

    # 7. Delete volumes folder
    Section "Delete volumes folder"
    $volPath = Join-Path $RepoRoot 'volumes'
    if (Test-Path $volPath) {
        Write-Host "› Removing '$volPath'..." -ForegroundColor Cyan
        Remove-Item -Recurse -Force -LiteralPath $volPath -ErrorAction SilentlyContinue
        Write-Host "  ✓ Removed volumes folder" -ForegroundColor Green
    } else {
        Write-Host "No 'volumes' folder found; skipping." -ForegroundColor DarkGray
    }

    # 8. (Optional) Prune dangling resources (commented out by default)
    # Section "Optional prune"
    # Run "docker system prune -f" -Description "Pruning dangling resources"

    Write-Host "`n✓ Cleanup completed in $([Math]::Round($sw.Elapsed.TotalMinutes,2)) min." -ForegroundColor Green
}
catch {
    Write-Host "`nNOTE: Cleanup encountered errors but continued: $($_.Exception.Message)" -ForegroundColor Yellow
    Write-Host "Elapsed: $([Math]::Round($sw.Elapsed.TotalMinutes,2)) min." -ForegroundColor Yellow
}
