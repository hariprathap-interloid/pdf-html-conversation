@echo off
rem pdf2html-ai: first run sets up .venv and Chromium, then serves http://127.0.0.1:8020
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Setting up the Python environment...
  python -m venv .venv || goto :err
  .venv\Scripts\python -m pip install -q -r requirements.txt || goto :err
  .venv\Scripts\python -m playwright install chromium || goto :err
)
set PYTHONIOENCODING=utf-8
echo Open http://127.0.0.1:8020
start "" http://127.0.0.1:8020
.venv\Scripts\python -m app.server
goto :eof
:err
echo Setup failed. See the messages above.
pause
