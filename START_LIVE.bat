@echo off
setlocal
cd /d "%~dp0"
echo REAL AUTOMATIC TRADING: $100 agent capital, $40 trailing shutdown trigger.
echo Bitcoin is blocked. Options, futures, borrowing, and transfers are disabled.
echo Keep this window open for monitoring. STOP_LIVE.bat requests owned-position exits.
if not exist ".venv\Scripts\python.exe" (
  echo Run install-webull.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" live_agent.py --run --prompt
pause
