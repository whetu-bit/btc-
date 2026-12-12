@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

set "ROOT=%~dp0"
if exist "C:\_EAgent\tools\python312\python.exe" (
  set "PY=C:\_EAgent\tools\python312\python.exe"
) else (
  set "PY=python"
)
set "PIDFILE=%ROOT%data\app.pid"
set "PORT=8000"

cd /d "%ROOT%"
if not exist "%ROOT%data" mkdir "%ROOT%data"
if not exist "%ROOT%logs" mkdir "%ROOT%logs"

if exist "!PIDFILE!" (
  set "OLD_PID="
  for /f "usebackq delims=" %%A in ("!PIDFILE!") do set "OLD_PID=%%A"
  if defined OLD_PID (
    call :alive !OLD_PID!
    if "!ALIVE!"=="1" (
      echo [INFO] Already running PID=!OLD_PID!
      start "" "http://127.0.0.1:!PORT!/"
      exit /b 0
    )
  )
  del /f /q "!PIDFILE!" >nul 2>&1
)

netstat -ano | findstr /R /C:":!PORT! .*LISTENING" >nul 2>&1
if not errorlevel 1 (
  echo [ERROR] Port !PORT! already in use. Run stop.bat first.
  exit /b 1
)

echo [INFO] Starting http://127.0.0.1:!PORT!/
start "BTC Research" /min "!PY!" "!ROOT!run.py"

set /a N=0
:wait
ping -n 2 127.0.0.1 >nul
set /a N+=1
netstat -ano | findstr /R /C:":!PORT! .*LISTENING" >nul 2>&1
if not errorlevel 1 goto ready
if !N! GEQ 30 goto failed
goto wait

:ready
echo [OK] Server up.
start "" "http://127.0.0.1:!PORT!/"
exit /b 0

:failed
echo [ERROR] Start timeout. Check logs\app.log
exit /b 1

:alive
set "ALIVE=0"
if "%~1"=="" exit /b 0
tasklist /FI "PID eq %~1" 2>nul | findstr /R /C:"python.exe" >nul 2>&1
if not errorlevel 1 set "ALIVE=1"
exit /b 0
