@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" app.py
) else (
  where py >nul 2>nul
  if errorlevel 1 (
    python app.py
  ) else (
    py -3 app.py
  )
)
echo.
echo If Python was not found, install Python from https://www.python.org/downloads/windows/
pause
