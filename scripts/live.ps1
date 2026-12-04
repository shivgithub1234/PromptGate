$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
if (-not (Test-Path -LiteralPath '.env')) {
    Write-Error 'Configure .env with DEMO_MODE=false, LOCAL_MODE=true and a persistent MASTER_KEY first.'
}
# Avoid inherited demo flags overriding the local .env configuration.
foreach ($setting in @('DEMO_MODE', 'LOCAL_MODE', 'DATABASE_URL', 'REDIS_URL', 'MASTER_KEY')) {
    Remove-Item -LiteralPath "Env:$setting" -ErrorAction SilentlyContinue
}
$env:PYTHONUTF8 = '1'
& '.\.venv\Scripts\python.exe' -m uvicorn gateway.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
