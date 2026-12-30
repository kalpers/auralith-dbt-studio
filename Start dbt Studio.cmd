@echo off
title dbt Studio
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo dbt Studio isn't set up yet. Follow the first-time steps in webapp\README.md.
  pause
  exit /b 1
)
echo Starting dbt Studio. Keep this window open while you use it, and close it to stop.
".venv\Scripts\python.exe" webapp\run.py --open %*
if errorlevel 1 pause
