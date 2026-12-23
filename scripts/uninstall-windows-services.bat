@echo off
rem Stop and remove CompetitorAgent services (run as Administrator)
setlocal
if "%NSSM%"=="" set NSSM=nssm.exe
where %NSSM% >nul 2>nul || (
  echo [ERROR] nssm.exe not found. Set NSSM=C:\path\nssm.exe
  exit /b 1
)
for %%s in (CompetitorAgentAPI CompetitorAgentWeb CompetitorAgentWorker) do (
  %NSSM% stop %%s >nul 2>nul
  %NSSM% remove %%s confirm
)
echo Services removed.
