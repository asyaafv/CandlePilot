@echo off
setlocal
cd /d "%~dp0"
echo Installing the optional official Webull SDK into a local virtual environment.
if not exist ".venv\Scripts\python.exe" (
  where py >nul 2>nul
  if errorlevel 1 (
    python -m venv .venv
  ) else (
    py -3 -m venv .venv
  )
)
if not exist ".venv\Scripts\python.exe" goto failed
".venv\Scripts\python.exe" -m pip install -r requirements-webull.txt
if errorlevel 1 goto failed
echo Installed. Close the agent if running, then double-click START.bat.
pause
exit /b 0
:failed
echo Installation failed. Check Python and your internet connection. See the error above.
pause
exit /b 1
