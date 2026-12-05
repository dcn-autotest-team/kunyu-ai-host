@echo off
setlocal EnableExtensions
chcp 65001 >nul

rem 采集器服务地址：默认 150 主部署 8010。
rem 设置页的“一键下载并启动”会从当前页面 origin 注入 KUNYU_CAPTURE_SERVER，
rem 因此本机回退（127.0.0.1）或换域名/端口时无需改本文件。
if not defined KUNYU_CAPTURE_SERVER set "KUNYU_CAPTURE_SERVER=https://192.168.41.150:8010"

set "ZIP_URL=%KUNYU_CAPTURE_SERVER%/assets/downloads/kunyu-capture-app-20261204.zip?v=11"
set "ZIP=%TEMP%\kunyu-capture.zip"
set "DIR=%TEMP%\kunyu-capture-app"

echo [kunyu] Downloading external capture app...
echo [kunyu] Server: %KUNYU_CAPTURE_SERVER%

rem 优先用 Windows 自带 curl：-k 跳过自签证书，--noproxy 避免系统代理拦截内网地址。
where curl.exe >nul 2>nul
if errorlevel 1 goto ps_download
curl.exe -k --noproxy "*" --fail --silent --show-error --location --retry 2 --output "%ZIP%" "%ZIP_URL%"
if errorlevel 1 goto fail
goto extract

:ps_download
rem 无 curl 时的回退：TLS1.2 + 自签证书放行 + 绕过系统代理。
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; [Net.ServicePointManager]::ServerCertificateValidationCallback={$true}; $proxy=New-Object System.Net.WebProxy; [System.Net.WebRequest]::DefaultWebProxy=$proxy; Invoke-WebRequest -UseBasicParsing -Uri $env:ZIP_URL -OutFile $env:ZIP"
if errorlevel 1 goto fail

:extract
powershell -NoProfile -ExecutionPolicy Bypass -Command "if (Test-Path $env:DIR) { Remove-Item $env:DIR -Recurse -Force }; Expand-Archive -Force $env:ZIP $env:DIR"
if errorlevel 1 goto fail

start "" "%DIR%\kunyu-capture-app\start-demo.cmd"
exit /b 0

:fail
echo [kunyu] Failed. Check network / certificate, or download the zip manually from the settings page.
echo         1) Browser can open %KUNYU_CAPTURE_SERVER%/manage.html#settings
echo         2) Corporate proxy must bypass the intranet host (192.168.*)
echo         3) Or use "Download zip" on the settings page, then run start-demo.cmd
pause
exit /b 1
