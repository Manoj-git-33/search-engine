# ElectroMind AI / REL Group — One-command local setup helper (Windows PowerShell)
# Usage:  powershell -ExecutionPolicy Bypass -File .\setup_services.ps1

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot

Write-Host "`n=== 1. Python environment ===" -ForegroundColor Cyan
if (Get-Command py -ErrorAction SilentlyContinue) {
    py -3.13 -m pip install -r (Join-Path $RepoRoot "requirements.txt")
} else {
    python -m pip install -r (Join-Path $RepoRoot "requirements.txt")
}

Write-Host "`n=== 2. App .env ===" -ForegroundColor Cyan
$AppEnv = Join-Path $RepoRoot ".env"
if (-not (Test-Path $AppEnv)) {
    Copy-Item (Join-Path $RepoRoot ".env.example") $AppEnv
    Write-Host "Created .env from .env.example (edit optional keys if needed)."
} else {
    Write-Host ".env already exists (leaving untouched)."
}

Write-Host "`n=== 3. Docker Desktop check ===" -ForegroundColor Cyan
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "Docker CLI not found on PATH. Install Docker Desktop first, then re-run this script." -ForegroundColor Yellow
    exit 1
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Docker Desktop engine is not running. Start Docker Desktop first, then re-run this script." -ForegroundColor Yellow
    exit 1
}

Write-Host "`n=== 4. SearXNG (http://127.0.0.1:8080) ===" -ForegroundColor Cyan
$SxDir = Join-Path $RepoRoot "services\searxng"
$SxEnv = Join-Path $SxDir ".env"
if (-not (Test-Path $SxEnv)) {
    Copy-Item (Join-Path $SxDir ".env.example") $SxEnv
}
$SxCfgDir = Join-Path $SxDir "core-config"
$SxCfg = Join-Path $SxCfgDir "settings.yml"
if (-not (Test-Path $SxCfg)) {
    New-Item -ItemType Directory -Force -Path $SxCfgDir | Out-Null
    $RandBytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($RandBytes)
    $Secret = -join ($RandBytes | ForEach-Object { $_.ToString("x2") })
    $Template = Get-Content (Join-Path $SxDir "settings.template.yml") -Raw
    $Template.Replace("REPLACE_WITH_RANDOM_64_HEX_SECRET", $Secret) | Set-Content -Path $SxCfg -Encoding UTF8
    Write-Host "Generated services/searxng/core-config/settings.yml with random secret_key."
}
Push-Location $SxDir
docker compose up -d
Pop-Location

Write-Host "`n=== 5. Firecrawl v2 (http://127.0.0.1:3002) ===" -ForegroundColor Cyan
$FcDir = Join-Path $RepoRoot "services\firecrawl"
$FcEnv = Join-Path $FcDir ".env"
if (-not (Test-Path $FcEnv)) {
    Copy-Item (Join-Path $FcDir ".env.example") $FcEnv
}
Push-Location $FcDir
docker compose up -d
Pop-Location

Write-Host "`n=== 6. Ollama / Qwen 3.5 4B check ===" -ForegroundColor Cyan
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    ollama list | Select-String "qwen3.5:4b" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Pulling qwen3.5:4b (~3.3 GB)..."
        ollama pull qwen3.5:4b
    } else {
        Write-Host "qwen3.5:4b already installed in Ollama."
    }
} else {
    Write-Host "Ollama not found. Install from https://ollama.com and run: ollama pull qwen3.5:4b" -ForegroundColor Yellow
}

Write-Host "`n=== Done! ===" -ForegroundColor Green
Write-Host "Start web portal:  py -3.13 -m uvicorn rel_engine.web.app:app --host 127.0.0.1 --port 8000"
Write-Host "Dashboard:         http://127.0.0.1:8000/"
Write-Host "Provider health:   http://127.0.0.1:8000/api/providers/health"
