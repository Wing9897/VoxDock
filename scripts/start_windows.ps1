# Launches the Samsung-style bottom-right floating AI English Tutor (Zero Docker, Zero Browser).
# Usage: .\scripts\start_windows.ps1

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $Root "backend\.venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Error "Missing Python virtualenv at $VenvPython."
    exit 1
}

Set-Location (Join-Path $Root "backend")
& $VenvPython -m app.desktop_ui
