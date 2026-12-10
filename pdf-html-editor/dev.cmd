@echo off
rem Development: backend on :8010 and Vite (hot reload) on :5180
cd /d "%~dp0"
start "editor backend" cmd /k "cd backend && ..\.venv\Scripts\python -m editor"
cd frontend
call npm run dev
