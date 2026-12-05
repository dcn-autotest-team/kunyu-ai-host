@echo off
rem 一键启动：优先使用 KUNYU_CAPTURE_SERVER（设置页的一键脚本会注入当前页面地址），
rem 未设置时回退到 150 主部署 8010。
cd /d "%~dp0"
if not defined KUNYU_CAPTURE_SERVER set "KUNYU_CAPTURE_SERVER=https://192.168.41.150:8010"

rem 无人值守流程：自动打开采集页（画面和会议都会自动开始），采集器自动开始采集。
set "PAGE_URL=%KUNYU_CAPTURE_SERVER%/host.html?capture=app&oneclick=1&autostart=1"
set "DEMO_PROFILE=%LOCALAPPDATA%\kunyu-demo-browser"
set "BROWSER="
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not defined BROWSER if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
if not defined BROWSER if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "BROWSER=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined BROWSER if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "BROWSER=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"

if not defined BROWSER goto default_browser
rem 独立演示浏览器配置：自动播放 + 忽略自签证书 + 最大化，现场无需再点证书/声音。
rem 独立 user-data-dir 不干扰用户自己的浏览器标签/代理设置；证书放行也只作用于该配置。
start "" "%BROWSER%" --user-data-dir="%DEMO_PROFILE%" --no-first-run --no-default-browser-check --ignore-certificate-errors --autoplay-policy=no-user-gesture-required --start-maximized "%PAGE_URL%"
goto browser_opened

:default_browser
rem 没有 Edge/Chrome 时退回默认浏览器；页面会提示点一次「开启声音」。
start "" "%PAGE_URL%"

:browser_opened
call start.cmd --server "%KUNYU_CAPTURE_SERVER%" --insecure --autostart
