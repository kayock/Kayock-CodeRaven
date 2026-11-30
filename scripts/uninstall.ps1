# Kayock CodeRaven uninstaller (Windows PowerShell).
param(
    [switch]$Purge
)
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$BinDir = if ($env:CODE_RAVEN_BIN_DIR) { $env:CODE_RAVEN_BIN_DIR } else { Join-Path $env:USERPROFILE "bin" }

Write-Host "== Kayock CodeRaven uninstaller =="
$Launcher = Join-Path $BinDir "coderaven.cmd"
if (Test-Path $Launcher) { Remove-Item $Launcher; Write-Host "launcher removed: $Launcher" }

if ($Purge) {
    foreach ($dir in @(".venv", "data", (Join-Path "benchmarks" "corpus"))) {
        $path = Join-Path $Here $dir
        if (Test-Path $path) { Remove-Item -Recurse -Force $path; Write-Host "removed: $path" }
    }
} else {
    Write-Host "(kept .venv and data\; run with -Purge to remove them)"
}
Write-Host "Uninstall complete. Remaining files are the plain source tree."
