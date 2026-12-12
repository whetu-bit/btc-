@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

set "ROOT=%~dp0"
set "RUNPY=%ROOT%run.py"
set "PIDFILE=%ROOT%data\app.pid"
set "TOKENFILE=%ROOT%data\stop.token"
set "PORT=8000"
set "PS=powershell -NoProfile -ExecutionPolicy Bypass"
set "STOPPED=0"
set "FAILED=0"

cd /d "%ROOT%"

rem 1) 按 pid 文件处理（身份不符则提示且不终止）
if exist "!PIDFILE!" (
  set "PID="
  for /f "usebackq delims=" %%A in ("!PIDFILE!") do set "PID=%%A"
  if defined PID (
    call :stop_pid !PID!
  )
  del /f /q "!PIDFILE!" >nul 2>&1
)

rem 2) 端口兜底：只有确认是本项目进程才停止
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":!PORT! .*LISTENING"') do (
  call :stop_pid %%P
)

if "!FAILED!"=="1" (echo [ERROR] Failed to stop this project instance. See messages above. & exit /b 1)
if "!STOPPED!"=="1" (echo [OK] Stopped.) else (echo [INFO] No running instance of this project.)

:stop_pid
if "%~1"=="" exit /b 0
set "IS_OURS=0"
for /f "delims=" %%R in ('%PS% -File "%ROOT%scripts\proc_identity.ps1" -TargetPid %~1 -RunPyPath "!RUNPY!" ^| findstr /B /C:"IS_OURS=1"') do set "IS_OURS=1"
if not "!IS_OURS!"=="1" (
  echo [WARN] PID %~1 is not this project. Skipped.
  exit /b 0
)
%PS% -File "%ROOT%scripts\stop_app.ps1" -TargetPid %~1 -RunPyPath "!RUNPY!" -StopTokenFile "!TOKENFILE!" -Port !PORT!
if errorlevel 3 (echo [ERROR] Forced kill did not terminate PID %~1. & set "FAILED=1" & exit /b 0)
if errorlevel 2 (echo [WARN] stop_app identity check failed for PID %~1. & set "FAILED=1" & exit /b 0)
if errorlevel 1 (echo [ERROR] stop_app.ps1 failed with exit code !ERRORLEVEL! for PID %~1. & set "FAILED=1" & exit /b 0)
if not errorlevel 1 set "STOPPED=1"
exit /b 0
