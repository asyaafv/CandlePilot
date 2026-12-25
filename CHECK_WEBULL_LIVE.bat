@echo off
setlocal
cd /d "%~dp0"
echo This checks LIVE account-list access only. It cannot place trades.
echo Keys are entered privately and are not saved by this check.
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" preflight.py --environment live --prompt
) else (
  where py >nul 2>nul
  if errorlevel 1 (
    python preflight.py --environment live --prompt
  ) else (
    py -3 preflight.py --environment live --prompt
  )
)
echo.
pause
