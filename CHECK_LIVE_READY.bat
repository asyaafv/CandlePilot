@echo off
setlocal
cd /d "%~dp0"
echo Checking live data, available cash, and order previews. No real orders will be submitted.
if not exist ".venv\Scripts\python.exe" (
  echo Run install-webull.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" live_agent.py --prompt
pause
