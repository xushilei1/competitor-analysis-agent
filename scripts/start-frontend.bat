@echo off
rem Start frontend (Next.js) on 0.0.0.0:3000; proxies /api/v1/* to BACKEND_ORIGIN (default http://127.0.0.1:8000)
setlocal
set ROOT=%~dp0..
cd /d "%ROOT%\frontend"
if "%BACKEND_ORIGIN%"=="" set BACKEND_ORIGIN=http://127.0.0.1:8000
if not exist node_modules (
  call pnpm install || exit /b 1
)
if not exist .next (
  echo Building frontend with BACKEND_ORIGIN=%BACKEND_ORIGIN% ...
  call pnpm build || exit /b 1
)
echo Starting frontend on http://0.0.0.0:3000 ...
call pnpm exec next start -H 0.0.0.0 -p 3000
