@echo off
rem Optional: install a separate worker process as a Windows service (run as Administrator).
rem Use this only when backend\.env sets WORKER_MODE=process (the API service then stops running jobs itself).
setlocal
set ROOT=%~dp0..
if "%NSSM%"=="" set NSSM=nssm.exe
where %NSSM% >nul 2>nul || (
  echo [ERROR] nssm.exe not found. Download from https://nssm.cc and add to PATH, or set NSSM=C:\path\nssm.exe
  exit /b 1
)
set BACKEND=%ROOT%\backend
if not exist "%BACKEND%\logs" mkdir "%BACKEND%\logs"
%NSSM% install CompetitorAgentWorker "%BACKEND%\.venv\Scripts\python.exe" "-m app.worker_main"
%NSSM% set CompetitorAgentWorker AppDirectory "%BACKEND%"
%NSSM% set CompetitorAgentWorker DisplayName "Competitor Agent Worker"
%NSSM% set CompetitorAgentWorker AppStdout "%BACKEND%\logs\worker.log"
%NSSM% set CompetitorAgentWorker AppStderr "%BACKEND%\logs\worker.err.log"
%NSSM% set CompetitorAgentWorker AppRotateFiles 1
%NSSM% set CompetitorAgentWorker AppRotateOnline 1
%NSSM% set CompetitorAgentWorker AppRotateBytes 10485760
%NSSM% set CompetitorAgentWorker Start SERVICE_AUTO_START
%NSSM% set CompetitorAgentWorker AppExit Default Restart
%NSSM% start CompetitorAgentWorker
echo Worker service installed: CompetitorAgentWorker
