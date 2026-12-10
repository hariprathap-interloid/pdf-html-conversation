@echo off
rem PDF -> HTML editor: sets itself up on first run, then serves http://127.0.0.1:8010
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating the Python environment...
  python -m venv .venv || goto :error
  ".venv\Scripts\python" -m pip install -q -r backend\requirements.txt || goto :error
  ".venv\Scripts\python" -m playwright install chromium || goto :error
)
if not exist "frontend\dist\index.html" (
  echo Building the frontend...
  pushd frontend
  call npm install --no-audit --no-fund || goto :error
  call npm run build || goto :error
  popd
)
cd backend
echo Open http://127.0.0.1:8010  (Ctrl+C to stop)
start "" http://127.0.0.1:8010
"..\.venv\Scripts\python" -m editor
goto :eof
:error
echo Setup failed. See the messages above.
pause
