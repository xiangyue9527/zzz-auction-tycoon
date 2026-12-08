@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Auction Tycoon Launcher

rem ============================================================
rem  Three-tier Python resolution:
rem    1) runtime\python  - private copy downloaded by this script
rem    2) system Python   - py launcher or python on PATH
rem    3) download        - tools\get_python.ps1 (PowerShell only,
rem                         works even when NO Python exists yet)
rem  Then hands over to tools\bootstrap.py, which does admin
rem  elevation, venv creation, dependency install and starts the app.
rem  Keep this file ASCII-only: cmd may mis-parse non-ASCII
rem  characters inside ( ) blocks on some code pages.
rem ============================================================

set "PYEXE="
set "PYARGS="

for /d %%D in ("%~dp0runtime\cpython-*") do if exist "%%D\python.exe" set "PYEXE=%%D\python.exe"

if not defined PYEXE (
    for %%V in (3.10 3.11 3.12 3.9 3.8) do (
        if not defined PYEXE (
            py -%%V -c "import sys" >nul 2>&1 && set "PYEXE=py" && set "PYARGS=-%%V"
        )
    )
)
if not defined PYEXE (
    python -c "import sys;sys.exit(0 if (3,8)<=sys.version_info<(3,13) else 1)" >nul 2>&1 && set "PYEXE=python"
)

if not defined PYEXE (
    echo.
    echo ============================================================
    echo  No Python found. Downloading a private copy ^(~28 MB^).
    echo  This happens only once and does NOT touch your system Python.
    echo ============================================================
    echo.
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\get_python.ps1"
    for /d %%D in ("%~dp0runtime\cpython-*") do if exist "%%D\python.exe" set "PYEXE=%%D\python.exe"
)

if not defined PYEXE goto :no_python

echo ============================================================
echo  Auction Tycoon - starting
echo ============================================================
echo.
"%PYEXE%" %PYARGS% "tools\bootstrap.py" %*
set "RC=%errorlevel%"
echo.
if not "%RC%"=="0" (
    echo [ERROR] Startup failed ^(exit code %RC%^).
    echo         See install-log.txt in this folder for details.
    echo.
    pause
)
exit /b %RC%

:no_python
echo.
echo [ERROR] Could not obtain Python 3.8 - 3.12.
echo.
echo   The automatic download also failed. Please check:
echo     1^) Network / proxy is working
echo     2^) Read install-log.txt in this folder for the exact error
echo     3^) Or install Python 3.10 manually from
echo        https://www.python.org/downloads/
echo        and tick "Add python.exe to PATH" during setup
echo.
pause
exit /b 1
