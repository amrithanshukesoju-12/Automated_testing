@echo off
REM Windows convenience wrapper for the Automated Testing Agent.
REM
REM   qa https://your-site.com
REM   qa --live
REM   qa --help
REM
REM First-time setup (PowerShell or cmd):
REM   python -m venv .venv
REM   .venv\Scripts\pip install -r requirements-dev.txt
REM   .venv\Scripts\playwright install chromium
setlocal
cd /d "%~dp0"
set "PLAYWRIGHT_BROWSERS_PATH=%CD%\.pw-browsers"

if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment not found. Run these once, then retry:
  echo     python -m venv .venv
  echo     .venv\Scripts\pip install -r requirements-dev.txt
  echo     .venv\Scripts\playwright install chromium
  exit /b 1
)

".venv\Scripts\python.exe" -m qa_agent %*
