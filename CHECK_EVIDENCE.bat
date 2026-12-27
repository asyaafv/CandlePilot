@echo off
setlocal
cd /d "%~dp0"
echo Fetching real ticker news and primary-source reports. No brokerage orders.
if not exist ".venv\Scripts\python.exe" (
  echo Run install-webull.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" evidence.py
pause
