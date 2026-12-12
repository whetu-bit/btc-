@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

set "ROOT=%~dp0"
if exist "C:\_EAgent\tools\python312\python.exe" (
  set "PY=C:\_EAgent\tools\python312\python.exe"
) else (
  set "PY=python"
)
set "RUNPY=%ROOT%run.py"
set "PIDFILE=%ROOT%data\app.pid"
set "PORT=8000"
set "PS=powershell -NoProfile -ExecutionPolicy Bypass"
set "NO_OPEN=0"
if /I "%~1"=="--no-open" set "NO_OPEN=1"

cd /d "%ROOT%"
if not exist "%ROOT%data" mkdir "%ROOT%data"
if not exist "%ROOT%logs" mkdir "%ROOT%logs"

rem 已有 pid：必须确认该 pid 的命令行包含本项目 run.py，才算本项目已启动
if exist "!PIDFILE!" (
  set "OLD_PID="
  for /f "usebackq delims=" %%A in ("!PIDFILE!") do set "OLD_PID=%%A"
  if defined OLD_PID (
    set "IS_OURS=0"
    for /f "delims=" %%R in ('%PS% -File "%ROOT%scripts\proc_identity.ps1" -TargetPid !OLD_PID! -RunPyPath "!RUNPY!" ^| findstr /B /C:"IS_OURS=1"') do set "IS_OURS=1"
    if "!IS_OURS!"=="1" (
      echo [INFO] Already running PID=!OLD_PID!
      if "!NO_OPEN!"=="0" start "" "http://127.0.0.1:!PORT!/"
      exit /b 0
    ) else (
      echo [WARN] Stale pid file: PID !OLD_PID! is not this project. Removing pid file.
    )
  )
  del /f /q "!PIDFILE!" >nul 2>&1
)

rem 端口占用：只陈述事实，不断言归属
netstat -ano | findstr /R /C:":!PORT! .*LISTENING" >nul 2>&1
if not errorlevel 1 (
  set "PORT_PID="
  for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":!PORT! .*LISTENING"') do if not defined PORT_PID set "PORT_PID=%%P"
  set "PORT_NAME=unknown"
  if defined PORT_PID (
    for /f "tokens=1 delims=," %%N in ('tasklist /FI "PID eq !PORT_PID!" /FO CSV /NH 2^>nul') do if not defined PORT_NAME_SET set "PORT_NAME=%%~N" & set "PORT_NAME_SET=1"
  )
  echo [ERROR] Port !PORT! is already in use. Cannot start.
  echo         Occupying PID=!PORT_PID!  Process=!PORT_NAME!
  echo         If it is this project, run stop.bat. Otherwise free the port or change PORT in .env
  exit /b 1
)

echo [INFO] Starting http://127.0.0.1:!PORT!/
start "BTC Research" /min "!PY!" "!RUNPY!"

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
if "!NO_OPEN!"=="0" start "" "http://127.0.0.1:!PORT!/"
exit /b 0

:failed
echo [ERROR] Start timeout. Check logs\app.log
exit /b 1
