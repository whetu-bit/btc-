@echo off
setlocal EnableExtensions
chcp 65001 >nul

set "ROOT=%~dp0"
set "PIDFILE=%ROOT%data\app.pid"
set "PORT=8000"
set "STOPPED=0"

cd /d "%ROOT%"

if exist "%PIDFILE%" (
  set /p PID=<"%PIDFILE%"
  call :kill %PID%
)
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":%PORT% .*LISTENING"') do (
  call :kill %%P
)
if exist "%PIDFILE%" del /f /q "%PIDFILE%" >nul 2>&1

if "%STOPPED%"=="1" (echo [OK] Stopped.) else (echo [INFO] No running instance.)
exit /b 0

:kill
if "%~1"=="" exit /b 0
tasklist /FI "PID eq %~1" 2>nul | findstr /R /C:"python.exe" >nul 2>&1
if errorlevel 1 exit /b 0
taskkill /PID %~1 /T /F >nul 2>&1
if not errorlevel 1 (
  echo [INFO] Killed PID=%~1
  set "STOPPED=1"
)
exit /b 0
