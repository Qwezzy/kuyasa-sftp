# Start the Kuyasa SFTP Transfer Service on http://127.0.0.1:8000
#
# Usage (PowerShell):
#   cd C:\Users\dell\Kuyasa
#   .\scripts\start.ps1
#
# Optional: set your own secrets before running:
#   $env:KUYASA_KEY_PASSPHRASE = "your-strong-passphrase"
#   $env:KUYASA_API_SECRET = "your-api-token"

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot\..

if (-not $env:KUYASA_KEY_PASSPHRASE) {
    $env:KUYASA_KEY_PASSPHRASE = "dev-change-me-passphrase"
    Write-Host "Using default KUYASA_KEY_PASSPHRASE (change this in production)." -ForegroundColor Yellow
}

if (-not $env:KUYASA_API_SECRET) {
    $env:KUYASA_API_SECRET = "dev-api-token"
    Write-Host "Using default KUYASA_API_SECRET = dev-api-token" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Dashboard:  http://127.0.0.1:8000" -ForegroundColor Green
Write-Host "API docs:   http://127.0.0.1:8000/docs" -ForegroundColor Green
Write-Host "API token:  $env:KUYASA_API_SECRET" -ForegroundColor Cyan
Write-Host ""
Write-Host "Press Ctrl+C to stop the server." -ForegroundColor DarkGray
Write-Host ""

python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload