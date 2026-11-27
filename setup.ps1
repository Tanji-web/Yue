$ErrorActionPreference = 'Stop'

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is not installed. Install it from https://docs.astral.sh/uv/getting-started/installation/ and reopen PowerShell."
}

function Invoke-UvCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$UvArguments
    )

    & uv @UvArguments
    if ($LASTEXITCODE -ne 0) {
        $commandText = "uv " + ($UvArguments -join ' ')
        throw "Command '$commandText' failed with exit code $LASTEXITCODE. Setup has stopped; fix the error before continuing."
    }
}

Write-Host "Installing Yue and development dependencies..." -ForegroundColor Cyan
Invoke-UvCommand -UvArguments @('sync', '--group', 'dev')

if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
    Write-Host "Created .env from .env.example. Empty optional Telegram values are ignored until Telegram setup is enabled." -ForegroundColor Yellow
}

Write-Host "Creating encrypted local database..." -ForegroundColor Cyan
Invoke-UvCommand -UvArguments @('run', 'companion', 'init')

Write-Host "Running diagnostics..." -ForegroundColor Cyan
Invoke-UvCommand -UvArguments @('run', 'companion', 'doctor')

Write-Host "Setup complete. Next: uv run companion set-api-key, then uv run companion chat." -ForegroundColor Green
