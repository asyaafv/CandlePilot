@echo off
setlocal
cd /d "%~dp0"
echo READ-ONLY candle analysis, macro headlines and model research. No orders.
if not exist ".venv\Scripts\python.exe" (
  echo Run install-webull.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" research_agent.py --watch --model --news --prompt
pause
