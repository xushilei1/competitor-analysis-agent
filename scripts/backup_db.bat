@echo off
rem Backup remote PostgreSQL database to backups\ using pg_dump (custom format).
rem Requires pg_dump in PATH (PostgreSQL client tools) and PGPASSWORD or pgpass.conf for user qiye_postgres.
rem Usage: backup_db.bat [backup_dir]
setlocal
set ROOT=%~dp0..
set BACKUP_DIR=%~1
if "%BACKUP_DIR%"=="" set BACKUP_DIR=%ROOT%\backups
where pg_dump >nul 2>nul || (
  echo [ERROR] pg_dump not found in PATH. Install PostgreSQL client tools, or run pg_dump on the database server.
  exit /b 1
)
if not exist "%BACKUP_DIR%" mkdir "%BACKUP_DIR%"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set STAMP=%%i
set OUTFILE=%BACKUP_DIR%\qiye_shujuku-%STAMP%.dump
pg_dump -h 192.168.88.140 -p 5432 -U qiye_postgres -d qiye_shujuku -Fc -f "%OUTFILE%" || exit /b 1
echo Backup written: %OUTFILE%
