@echo off
rem Start the KunTai digital-human host in the background (detached from the caller).
rem Usage: scripts\run-host.cmd [avatar_id] [port]
setlocal
cd /d "%~dp0.."
set "AVATAR=%~1"
if "%AVATAR%"=="" set "AVATAR=a36"
set "PORT=%~2"
if "%PORT%"=="" set "PORT=8010"
if "%KUNYU_LOG_DIR%"=="" set "KUNYU_LOG_DIR=D:\agent\logs\kunyu-ai-host"
if not exist "%KUNYU_LOG_DIR%" mkdir "%KUNYU_LOG_DIR%"
set PYTHONIOENCODING=utf-8
start /b "" ".venv\Scripts\python.exe" app.py --transport webrtc --model musetalk --avatar_id %AVATAR% --listenport %PORT% > "%KUNYU_LOG_DIR%\console.log" 2>&1
endlocal
