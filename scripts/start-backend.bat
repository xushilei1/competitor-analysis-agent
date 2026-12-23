@echo off
rem Start backend (FastAPI + inline worker) on 127.0.0.1:8000 using backend\.env
setlocal
set ROOT=%~dp0..
cd /d "%ROOT%\backend"
if not exist .venv\Scripts\python.exe (
  echo [ERROR] backend\.venv not found. Run: py -3.13 -m venv .venv ^&^& .venv\Scripts\python -m pip install -e ".[postgres,dev]"
  exit /b 1
)
if not exist logs mkdir logs
echo Starting backend on http://127.0.0.1:8000 ...
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
