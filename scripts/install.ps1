# Kayock CodeRaven installer (Windows PowerShell).
# Creates a venv, installs dependencies, and adds a `coderaven` launcher.
# Nothing is installed system-wide and no credentials are handled.
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Venv = Join-Path $Here ".venv"
$Python = if ($env:CODE_RAVEN_PYTHON) { $env:CODE_RAVEN_PYTHON } else { "python" }

Write-Host "== Kayock CodeRaven installer =="
Write-Host "project root: $Here"

& $Python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) { Write-Error "Python 3.12+ required" }

if (-not (Test-Path $Venv)) {
    Write-Host "== creating virtual environment =="
    & $Python -m venv $Venv
}

$Pip = Join-Path $Venv "Scripts\pip.exe"
$PyExe = Join-Path $Venv "Scripts\python.exe"
& $PyExe -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) { throw "The existing virtual environment must use Python 3.12 or later" }
& $Pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
Write-Host "== installing dependencies =="
& $Pip install -r (Join-Path $Here "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Required dependency installation failed" }
& $Pip install -r (Join-Path $Here "requirements-dev.txt")
if ($LASTEXITCODE -ne 0) { Write-Warning "Optional development tooling unavailable" }

Write-Host "== initializing database =="
Push-Location $Here
& $PyExe -c "from coderaven.api.context import build_context; ctx = build_context(); ctx.db.close(); print('database initialized')"
$InitExit = $LASTEXITCODE
Pop-Location
if ($InitExit -ne 0) { throw "Database initialization failed" }

$BinDir = if ($env:CODE_RAVEN_BIN_DIR) { $env:CODE_RAVEN_BIN_DIR } else { Join-Path $env:USERPROFILE "bin" }
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
$Launcher = Join-Path $BinDir "coderaven.cmd"
@"
@echo off
cd /d "$Here"
"$PyExe" -m coderaven.main %*
"@ | Set-Content -Path $Launcher -Encoding ASCII

Write-Host ""
Write-Host "Install complete."
Write-Host "  Start: coderaven (add $BinDir to PATH) or:"
Write-Host "  $PyExe -m coderaven.main"
Write-Host "  Then open http://127.0.0.1:8420"
Write-Host "Note: the test sandbox refuses untrusted repo tests on Windows unless"
Write-Host "      testing.sandbox: host is set explicitly (see docs/SECURITY.md)."
