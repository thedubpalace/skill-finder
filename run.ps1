# Run skill-finder web app (PowerShell)
param(
    [string]$BindHost = "",
    [int]$Port = 0,
    [switch]$Reload
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    Write-Host "Virtual environment not found at .venv — creating one..." -ForegroundColor Yellow
    python -m venv .venv
    & $PythonExe -m pip install -r requirements.txt
}

if (-not (Test-Path (Join-Path $ProjectRoot ".env"))) {
    if (Test-Path (Join-Path $ProjectRoot ".env.example")) {
        Copy-Item (Join-Path $ProjectRoot ".env.example") (Join-Path $ProjectRoot ".env")
        Write-Host "Created .env from .env.example" -ForegroundColor Cyan
    }
}

$argsList = @("-m", "uvicorn", "main:app", "--proxy-headers", "--forwarded-allow-ips", "*")
if ($BindHost) {
    $argsList += @("--host", $BindHost)
} else {
    $cfgHost = & $PythonExe -c "from app.config import settings; print(settings.host)"
    $argsList += @("--host", $cfgHost.Trim())
    $BindHost = $cfgHost.Trim()
}
if ($Port -gt 0) {
    $argsList += @("--port", "$Port")
} else {
    $cfgPort = & $PythonExe -c "from app.config import settings; print(settings.port)"
    $argsList += @("--port", $cfgPort.Trim())
    $Port = [int]$cfgPort.Trim()
}
if ($Reload) {
    $argsList += "--reload"
}

$DisplayHost = if ($BindHost -eq "0.0.0.0") { "127.0.0.1" } else { $BindHost }
Write-Host ""
Write-Host "  skill-finder is starting..." -ForegroundColor Green
Write-Host "  Open: http://${DisplayHost}:${Port}" -ForegroundColor Cyan
Write-Host ""

& $PythonExe @argsList
