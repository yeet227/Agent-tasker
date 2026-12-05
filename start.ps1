# Agent-Tasker Windows 11 Startup Script
$ErrorActionPreference = "Stop"

Write-Host "=== Agent-Tasker: Local-First Multi-Agent Assistant (Windows 11) ===" -ForegroundColor Cyan

if (-not (Test-Path ".venv")) {
    Write-Host "Creating Python virtual environment (.venv)..." -ForegroundColor Yellow
    python -m venv .venv
}

& .\.venv\Scripts\Activate.ps1
Write-Host "Installing Python dependencies..." -ForegroundColor Gray
pip install -r requirements.txt --quiet

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example (default: Ollama local + HITL dry_run)" -ForegroundColor Green
}

if (Test-Path "frontend\package.json") {
    if (-not (Test-Path "frontend\dist")) {
        Write-Host "Building React + Tailwind Dashboard..." -ForegroundColor Yellow
        Push-Location frontend
        npm install
        npm run build
        Pop-Location
    }
}

Write-Host "Starting Agent-Tasker Dashboard & API at http://127.0.0.1:8000 ..." -ForegroundColor Green
python -m agent_tasker.cli serve
