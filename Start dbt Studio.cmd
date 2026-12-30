@echo off
title dbt Studio
cd /d "%~dp0"
rem Newer Python launchers can install Python by themselves. Setup should ask people first.
set PYTHON_MANAGER_AUTOMATIC_INSTALL=false
set "OK=import sys; sys.exit(sys.version_info < (3, 11) or sys.maxsize < 2**32)"

set "PY=.venv\Scripts\python.exe"
if exist "%PY%" "%PY%" -c "%OK%" >nul 2>nul && goto found
for %%V in (3.14 3.13 3.12 3.11) do (
  set "PY=py -%%V"
  py -%%V -c "%OK%" >nul 2>nul && goto found
)
set "PY=python"
python -c "%OK%" >nul 2>nul && goto found

echo dbt Studio needs Python 3.11 or newer, 64-bit, and couldn't find it on this computer.
echo.
echo   1. Download it from https://www.python.org/downloads/
echo   2. Run the installer and tick "Add python.exe to PATH" if it asks.
echo   3. Double-click this file again.
goto stop

:found
%PY% webapp\setup.py
if errorlevel 1 goto stop
echo Starting dbt Studio. Keep this window open while you use it, and close it to stop.
".venv\Scripts\python.exe" webapp\run.py --open %*
if errorlevel 1 goto stop
exit /b 0

:stop
echo.
pause
exit /b 1
