# Requires: Docker, Docker Compose, Supabase CLI, uv (Python)
# Secrets are read from .env (see .env.example).
# Usage (from repo root):
#   powershell -ExecutionPolicy Bypass -File .\scripts\dev_up.ps1

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Exec {
    param(
        [Parameter(Mandatory=$true)][string]$Cmd
    )
    Write-Host "› $Cmd" -ForegroundColor Cyan
    & cmd.exe /c $Cmd
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $Cmd"
    }
}

function Section {
    param([string]$Title)
    Write-Host "`n=== $Title ===" -ForegroundColor Green
}

# Ensure we run from repo root
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
Set-Location $RepoRoot

# Load .env file if it exists
$envFile = Join-Path $RepoRoot ".env"
if (Test-Path $envFile) {
    Write-Host "Loading .env file..." -ForegroundColor Cyan
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*)\s*=\s*(.*)$') {
            $key = $matches[1].Trim()
            $value = $matches[2].Trim()
            # Remove quotes if present
            $value = $value -replace '^["'']|["'']$', ''
            [Environment]::SetEnvironmentVariable($key, $value, "Process")
            Write-Host "  Loaded: $key" -ForegroundColor DarkGray
        }
    }
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()

try {
    # Prerequisites check
    Section "Prerequisites check"

    # Check Docker is running
    Write-Host "Checking Docker..." -ForegroundColor Cyan
    $dockerInfo = docker info 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "Docker is not running. Please start Docker Desktop and try again."
    }
    Write-Host "  ✓ Docker is running" -ForegroundColor Green

    # Secrets: a .env file (loaded above and passed to the commands below)
    Write-Host "Checking secrets..." -ForegroundColor Cyan
    $Secrets = ""
    if (Test-Path $envFile) {
        Write-Host "  ✓ Using .env" -ForegroundColor Green
    } else {
        throw "No .env file found. Run 'Copy-Item .env.example .env' and fill in your API keys."
    }

    # Check port 8030 is available
    Write-Host "Checking port 8030..." -ForegroundColor Cyan
    $portInUse = Get-NetTCPConnection -LocalPort 8030 -ErrorAction SilentlyContinue
    if ($portInUse) {
        Write-Host "  ⚠ Port 8030 is in use, will attempt to clean up old containers" -ForegroundColor Yellow
    } else {
        Write-Host "  ✓ Port 8030 is available" -ForegroundColor Green
    }

    # 0. Delete volumes folder
    Section "0. Delete volumes folder"
    $volPath = Join-Path $RepoRoot 'volumes'
    if (Test-Path $volPath) {
        Write-Host "Removing '$volPath'..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force -LiteralPath $volPath -ErrorAction SilentlyContinue
    } else {
        Write-Host "No 'volumes' folder found; skipping." -ForegroundColor DarkGray
    }

    # 1. Start supabase
    Section "Start Supabase"
    Exec "$Secrets uv run -- supabase start"

    # 2. Reset supabase db
    Section "Reset Supabase DB"
    Exec "$Secrets uv run -- supabase db reset"

    # 2.5 Detect Supabase network
    Section "Detect Supabase network"

    # Try to read project_id from supabase/config.toml
    $projectId = $null
    $configPath = Join-Path $RepoRoot "supabase\config.toml"
    if (Test-Path $configPath) {
        $configContent = Get-Content $configPath
        foreach ($line in $configContent) {
            if ($line -match '^\s*project_id\s*=\s*"([^"]+)"') {
                $projectId = $matches[1]
                break
            }
        }
    }

    if (-not $projectId) {
        $projectId = "robin-funding-matcher"
    }

    Write-Host "Using project ID: $projectId" -ForegroundColor Cyan
    $kongContainer = "supabase_kong_$projectId"

    # Detect Supabase network from Kong container
    $supabaseNetwork = $null
    $networkInfo = docker inspect $kongContainer --format "{{range `$k,`$v := .NetworkSettings.Networks}}{{println `$k}}{{end}}" 2>$null
    if ($LASTEXITCODE -eq 0 -and $networkInfo) {
        $supabaseNetwork = ($networkInfo -split "`n")[0].Trim()
    }

    if ($supabaseNetwork) {
        Write-Host "  ✓ Found Supabase network: $supabaseNetwork" -ForegroundColor Green
        $supabaseUrl = "http://kong:8000"
    } else {
        Write-Host "  ℹ Supabase network not detected; workers will use host.docker.internal" -ForegroundColor Yellow
        $supabaseUrl = $null
    }

    # 3. Start Milvus
    Section "Start Milvus"
    Exec "docker compose -f docker-compose.milvus.yaml up -d"

    # 3.5. Start Attu (Milvus GUI)
    Section "Start Attu"
    Exec "docker compose -f docker-compose.attu.yaml up -d"

    # 4. Start outbox-vectorstore
    Section "Start outbox-vectorstore"
    if ($supabaseUrl) {
        $env:SUPABASE_URL = $supabaseUrl
        Exec "$Secrets docker compose -f .\docker-compose.outbox-vectorstore.yaml up -d --build"
        Remove-Item Env:\SUPABASE_URL -ErrorAction SilentlyContinue
    } else {
        Exec "$Secrets docker compose -f .\docker-compose.outbox-vectorstore.yaml up -d --build"
    }

    # Connect to Supabase network if available
    if ($supabaseNetwork) {
        Write-Host "Connecting outbox-vectorstore to Supabase network..." -ForegroundColor Cyan
        docker network connect $supabaseNetwork outbox-vectorstore 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  ✓ Connected outbox-vectorstore" -ForegroundColor Green
        }
    }

    # 5. Start outbox-codegen
    Section "Start outbox-codegen"
    if ($supabaseUrl) {
        $env:SUPABASE_URL = $supabaseUrl
        Exec "$Secrets docker compose -f .\docker-compose.outbox-codegen.yaml up -d --build"
        Remove-Item Env:\SUPABASE_URL -ErrorAction SilentlyContinue
    } else {
        Exec "$Secrets docker compose -f .\docker-compose.outbox-codegen.yaml up -d --build"
    }

    # Connect to Supabase network if available
    if ($supabaseNetwork) {
        Write-Host "Connecting outbox-codegen to Supabase network..." -ForegroundColor Cyan
        docker network connect $supabaseNetwork outbox-codegen 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  ✓ Connected outbox-codegen" -ForegroundColor Green
        }
    }

    # 5b. Start outbox-tagger (GLiNER NER + classification)
    Section "Start outbox-tagger"
    if ($supabaseUrl) {
        $env:SUPABASE_URL = $supabaseUrl
        Exec "$Secrets docker compose -f .\docker-compose.outbox-tagger.yaml up -d --build"
        Remove-Item Env:\SUPABASE_URL -ErrorAction SilentlyContinue
    } else {
        Exec "$Secrets docker compose -f .\docker-compose.outbox-tagger.yaml up -d --build"
    }

    if ($supabaseNetwork) {
        Write-Host "Connecting outbox-tagger to Supabase network..." -ForegroundColor Cyan
        docker network connect $supabaseNetwork outbox-tagger 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  ✓ Connected outbox-tagger" -ForegroundColor Green
        }
    }

    # 6. Build robin-matcher-code-runner
    Section "Build code-runner image"
    Exec "docker build -f code-runner/Dockerfile -t robin-matcher-code-runner ."

    # 7. Build robin-matcher
    Section "Build app image"
    Exec "docker build -f Dockerfile -t robin-matcher ."

    # 8. Clean up old API container if exists
    Section "Prepare API container"
    $containerName = "robin-matcher-api"
    $existingContainer = docker ps -a --filter "name=^/${containerName}$" --format "{{.ID}}" 2>$null
    if ($existingContainer) {
        Write-Host "Removing existing container: $containerName" -ForegroundColor Yellow
        docker rm -f $existingContainer 2>$null | Out-Null
        Write-Host "  ✓ Removed old container" -ForegroundColor Green
    } else {
        Write-Host "No existing container to remove" -ForegroundColor DarkGray
    }

    # 9. Run robin-matcher with named container
    Section "Run robin-matcher"

    # Build the docker run command
    $dockerRunArgs = @(
        "run"
        "-d"
        "--name", $containerName
        "--network=milvus"
        "--add-host=host.docker.internal:host-gateway"
        "-p", "8030:8000"
        "-e", "DOCKER_HOST=unix:///var/run/docker.sock"
    )

    # Add Supabase URL override if using internal network
    if ($supabaseUrl) {
        $dockerRunArgs += "-e", "SUPABASE_URL=$supabaseUrl"
    } else {
        $dockerRunArgs += "-e", "SUPABASE_URL"
    }

    # Add remaining environment variables
    $dockerRunArgs += "-e", "SUPABASE_SERVICE_ROLE_KEY"
    $dockerRunArgs += "-e", "COHERE_API_KEY"
    $dockerRunArgs += "-e", "OPENAI_API_KEY"
    $dockerRunArgs += "-e", "OPENROUTER_API_KEY"
    $dockerRunArgs += "-e", "LANGSMITH_API_KEY"
    $dockerRunArgs += "-e", "LANGSMITH_TRACING"
    $dockerRunArgs += "-e", "LANGSMITH_PROJECT"
    $dockerRunArgs += "-e", "LANGSMITH_ENDPOINT"
    $dockerRunArgs += "-e", "OPENCAGE_API_KEY"
    $dockerRunArgs += "-v", "//var/run/docker.sock:/var/run/docker.sock"
    $dockerRunArgs += "robin-matcher"

    $dockerCmd = "$Secrets docker " + ($dockerRunArgs -join " ")
    Exec $dockerCmd

    # Connect to Supabase network if available
    if ($supabaseNetwork) {
        Write-Host "Connecting API container to Supabase network..." -ForegroundColor Cyan
        docker network connect $supabaseNetwork $containerName 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  ✓ Connected API container" -ForegroundColor Green
        }
    }

    # 6c. Start scrape-worker (funding-program scraper). Reuses the
    # robin-matcher image built above, so it starts after the app image exists.
    Section "Start scrape-worker"
    if ($supabaseUrl) {
        $env:SUPABASE_URL = $supabaseUrl
        Exec "$Secrets docker compose -f .\docker-compose.scrape-worker.yaml up -d"
        Remove-Item Env:\SUPABASE_URL -ErrorAction SilentlyContinue
    } else {
        Exec "$Secrets docker compose -f .\docker-compose.scrape-worker.yaml up -d"
    }
    if ($supabaseNetwork) {
        Write-Host "Connecting scrape-worker to Supabase network..." -ForegroundColor Cyan
        docker network connect $supabaseNetwork scrape-worker 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  ✓ Connected scrape-worker" -ForegroundColor Green
        }
    }

    # 6d. Start freshness-worker (source change detection -> funding_programs.is_obsolete).
    # Reuses the robin-matcher image; free HTTP only (no SGAI/LLM).
    Section "Start freshness-worker"
    if ($supabaseUrl) {
        $env:SUPABASE_URL = $supabaseUrl
        Exec "$Secrets docker compose -f .\docker-compose.freshness-worker.yaml up -d"
        Remove-Item Env:\SUPABASE_URL -ErrorAction SilentlyContinue
    } else {
        Exec "$Secrets docker compose -f .\docker-compose.freshness-worker.yaml up -d"
    }
    if ($supabaseNetwork) {
        Write-Host "Connecting freshness-worker to Supabase network..." -ForegroundColor Cyan
        docker network connect $supabaseNetwork freshness-worker 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  ✓ Connected freshness-worker" -ForegroundColor Green
        }
    }

    # 7. Start Web UI
    Section "Start Web UI"

    # Check if port 3000 is available
    Write-Host "Checking port 3000..." -ForegroundColor Cyan
    $port3000 = Get-NetTCPConnection -LocalPort 3000 -ErrorAction SilentlyContinue
    if ($port3000) {
        Write-Host "  ⚠ Port 3000 is already in use. Skipping UI startup." -ForegroundColor Yellow
    } else {
        # Build UI image
        Write-Host "Building web-ui image..." -ForegroundColor Cyan
        docker build -f web-ui/Dockerfile -t robin-matcher-ui ./web-ui

        if ($LASTEXITCODE -eq 0) {
            # Start UI container
            Write-Host "Starting UI container on port 3000..." -ForegroundColor Cyan
            docker run -d `
                --name robin-matcher-ui `
                -p 3000:3000 `
                -e VITE_API_BASE_URL=http://localhost:8030 `
                robin-matcher-ui

            if ($LASTEXITCODE -eq 0) {
                Write-Host "  ✓ Web UI started successfully" -ForegroundColor Green
            } else {
                Write-Host "  ⚠ Failed to start UI container" -ForegroundColor Yellow
            }
        } else {
            Write-Host "  ⚠ Failed to build UI image" -ForegroundColor Yellow
        }
    }

    Write-Host "`n✓ All steps completed successfully in $([Math]::Round($sw.Elapsed.TotalMinutes,2)) min." -ForegroundColor Green
    Write-Host "`nServices available at:" -ForegroundColor Cyan
    Write-Host "  Web UI:          http://localhost:3000" -ForegroundColor White
    Write-Host "  API:             http://localhost:8030/docs" -ForegroundColor White
    Write-Host "  Health check:    http://localhost:8030/health" -ForegroundColor White
    Write-Host "  Attu (Milvus):   http://localhost:8001" -ForegroundColor White
    Write-Host "  Milvus Web UI:   http://localhost:9092/webui/" -ForegroundColor White
    Write-Host "  Milvus Health:   http://localhost:9092/healthz" -ForegroundColor White
    Write-Host "  MinIO Console:   http://localhost:9011 (minioadmin / minioadmin)" -ForegroundColor White
}
catch {
    Write-Host "`n✗ ERROR: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Script aborted after $([Math]::Round($sw.Elapsed.TotalMinutes,2)) min." -ForegroundColor Red
    exit 1
}
