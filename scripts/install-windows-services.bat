@echo off
rem Install CompetitorAgentAPI + CompetitorAgentWeb as Windows services via NSSM (run as Administrator).
rem NSSM: https://nssm.cc  (put nssm.exe in PATH or set NSSM=C:\path\to\nssm.exe)
setlocal
set ROOT=%~dp0..
if "%NSSM%"=="" set NSSM=nssm.exe
where %NSSM% >nul 2>nul || (
  echo [ERROR] nssm.exe not found. Download from https://nssm.cc and add to PATH, or set NSSM=C:\path\nssm.exe
  exit /b 1
)
for /f "delims=" %%i in ('where node.exe 2^>nul') do set NODE=%%i
if "%NODE%"=="" (
  echo [ERROR] node.exe not found in PATH
  exit /b 1
)
set BACKEND=%ROOT%\backend
set FRONTEND=%ROOT%\frontend
if not exist "%BACKEND%\.venv\Scripts\python.exe" (
  echo [ERROR] backend\.venv not found
  exit /b 1
)
if not exist "%BACKEND%\logs" mkdir "%BACKEND%\logs"
if not exist "%FRONTEND%\logs" mkdir "%FRONTEND%\logs"

rem ---- Build frontend once (BACKEND_ORIGIN is baked into Next rewrites) ----
if not exist "%FRONTEND%\node_modules" (
  pushd "%FRONTEND%"
  call pnpm install || (popd & exit /b 1)
  popd
)
pushd "%FRONTEND%"
set BACKEND_ORIGIN=http://127.0.0.1:8000
"%NODE%" "node_modules\next\dist\bin\next" build || (popd & exit /b 1)
popd

rem ---- API service (inline worker: collect/extract/synthesize/persist) ----
%NSSM% install CompetitorAgentAPI "%BACKEND%\.venv\Scripts\python.exe" "-m uvicorn app.main:app --host 127.0.0.1 --port 8000"
%NSSM% set CompetitorAgentAPI AppDirectory "%BACKEND%"
%NSSM% set CompetitorAgentAPI DisplayName "Competitor Agent API"
%NSSM% set CompetitorAgentAPI AppStdout "%BACKEND%\logs\api.log"
%NSSM% set CompetitorAgentAPI AppStderr "%BACKEND%\logs\api.err.log"
%NSSM% set CompetitorAgentAPI AppRotateFiles 1
%NSSM% set CompetitorAgentAPI AppRotateOnline 1
%NSSM% set CompetitorAgentAPI AppRotateBytes 10485760
%NSSM% set CompetitorAgentAPI Start SERVICE_AUTO_START
%NSSM% set CompetitorAgentAPI AppExit Default Restart

rem ---- Web service (Next.js; serves UI and proxies /api/v1/* to 127.0.0.1:8000) ----
%NSSM% install CompetitorAgentWeb "%NODE%" "node_modules\next\dist\bin\next start -H 0.0.0.0 -p 3000"
%NSSM% set CompetitorAgentWeb AppDirectory "%FRONTEND%"
%NSSM% set CompetitorAgentWeb DisplayName "Competitor Agent Web"
%NSSM% set CompetitorAgentWeb AppStdout "%FRONTEND%\logs\web.log"
%NSSM% set CompetitorAgentWeb AppStderr "%FRONTEND%\logs\web.err.log"
%NSSM% set CompetitorAgentWeb AppRotateFiles 1
%NSSM% set CompetitorAgentWeb AppRotateOnline 1
%NSSM% set CompetitorAgentWeb AppRotateBytes 10485760
%NSSM% set CompetitorAgentWeb Start SERVICE_AUTO_START
%NSSM% set CompetitorAgentWeb AppExit Default Restart

%NSSM% start CompetitorAgentAPI
%NSSM% start CompetitorAgentWeb
echo Services installed: CompetitorAgentAPI (127.0.0.1:8000) + CompetitorAgentWeb (0.0.0.0:3000)
echo Open http://^<this-machine-ip^>:3000
