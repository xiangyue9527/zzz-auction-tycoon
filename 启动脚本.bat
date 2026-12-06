@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Auction Tycoon Launcher

rem ============================================================
rem  This launcher only finds a Python and hands over to
rem  tools\bootstrap.py  (that script does admin elevation,
rem  venv creation, dependency install, and starts the app).
rem  Keep this file ASCII-only: cmd may mis-parse non-ASCII
rem  characters inside ( ) blocks on some code pages.
rem ============================================================

set "PY="
for %%V in (3.10 3.11 3.12 3.9 3.8) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "import sys;sys.exit(0 if (3,8)<=sys.version_info<(3,13) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY goto :no_python

echo ============================================================
echo  Auction Tycoon - starting
echo ============================================================
echo.
%PY% "tools\bootstrap.py" %*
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
echo [ERROR] Python 3.8 - 3.12 was not found on this machine.
echo.
echo   1^) Install Python 3.10:  https://www.python.org/downloads/
echo   2^) DURING INSTALL, tick "Add python.exe to PATH"
echo   3^) Then double-click this file again
echo.
pause
exit /b 1
