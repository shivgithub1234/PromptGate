$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    Write-Error 'Create the Python environment first. See README.md.'
}
$env:DEMO_MODE = 'true'
$env:DATABASE_URL = 'sqlite+aiosqlite:///./promptgate.db'
$env:REDIS_URL = ''
& '.\.venv\Scripts\python.exe' -m uvicorn gateway.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
