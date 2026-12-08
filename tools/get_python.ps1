# ============================================================
# Provision a PRIVATE CPython 3.10 into runtime\  (no installer)
#
# Approach copied from ZenlessZoneZero-OneDragon "Full-Environment":
#   ship uv.exe  ->  "uv python install 3.10"
#   -> uv downloads a standalone CPython build (python-build-standalone)
#   -> python.exe + DLLs + Lib + tcl live entirely inside runtime\
#
# Why not python-3.10.x-amd64.exe:
#   on a machine that already has 3.10, the official installer treats
#   TargetDir as a *repair* and silently installs elsewhere
#   (exit code 0 but the folder stays empty -- observed 2026-12-08).
#
# Exit codes: 0 ok, 1 no uv, 2 download failed, 3 verify failed
# ASCII-only on purpose: PowerShell 5.1 reads .ps1 as ANSI without a BOM.
# ============================================================
$ErrorActionPreference = 'Stop'

# $PSScriptRoot is the folder of this script (tools\). Fall back to
# MyInvocation for very old hosts.
$here = $PSScriptRoot
if (-not $here) { $here = Split-Path -Parent $MyInvocation.MyCommand.Path }
$root     = Split-Path -Parent $here
$uv       = Join-Path $root 'tools\uv\uv.exe'
$runtime  = Join-Path $root 'runtime'
$logPath  = Join-Path $root 'install-log.txt'

function Write-Log([string]$msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $msg
    Write-Host $line
    try { Add-Content -Path $logPath -Value $line -Encoding UTF8 } catch { }
}

if (-not (Test-Path $uv)) {
    Write-Log "ERROR: tools\uv\uv.exe is missing. The package is incomplete."
    exit 1
}

# already provisioned?  (we deliberately do NOT store the path in a file:
# the project folder may contain non-ASCII characters and an ASCII/ANSI
# text file would corrupt it. Callers glob runtime\cpython-* instead.)
$existing = Get-ChildItem -Path $runtime -Directory -Filter 'cpython-*' -ErrorAction SilentlyContinue |
            Where-Object { Test-Path (Join-Path $_.FullName 'python.exe') } |
            Select-Object -First 1
if ($existing) {
    Write-Log "Private Python already provisioned: $($existing.FullName)"
    exit 0
}

New-Item -ItemType Directory -Force -Path $runtime | Out-Null
$env:UV_CACHE_DIR = Join-Path $root '.uv-cache'
$env:UV_PYTHON_INSTALL_DIR = $runtime

Write-Log "------------------------------------------------------------"
Write-Log "Provisioning private CPython 3.10 with uv into $runtime"

$uvVer = & $uv --version 2>&1
Write-Log "uv: $uvVer"

Write-Log "uv python install 3.10 (downloads ~21 MB, 1-2 min)"
# uv writes progress to stderr; with ErrorActionPreference=Stop that would be
# treated as a terminating error, so relax it for this call and check exit code.
$ErrorActionPreference = 'Continue'
& $uv python install 3.10 --install-dir $runtime 2>&1 | ForEach-Object { Write-Log "  $_" }
$uvRc = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($uvRc -ne 0) {
    Write-Log "ERROR: uv python install failed with exit code $uvRc"
    exit 2
}

# "uv python find" has no --install-dir option; it honours
# UV_PYTHON_INSTALL_DIR, which is set above.
$ErrorActionPreference = 'Continue'
$py = (& $uv python find 3.10 2>&1 | Select-Object -Last 1)
$ErrorActionPreference = 'Stop'
if ($py -and ($py -match 'help|error|warning')) { $py = $null }
$py = ($py -as [string]).Trim()

if (-not $py -or -not (Test-Path $py)) {
    Write-Log "ERROR: uv reported no usable Python. Output: $py"
    exit 3
}

Write-Log "Resolved interpreter: $py"

try {
    $v = & $py -c "import sys,venv,sqlite3,ssl;print(sys.version.split()[0])"
    Write-Log "Verified: Python $v (venv/sqlite3/ssl importable)"
}
catch {
    Write-Log "ERROR: provisioned Python does not run: $($_.Exception.Message)"
    exit 3
}

Write-Log "Private Python is ready."
exit 0
