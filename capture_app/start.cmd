@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

echo [capture] 鲲语外挂音频采集器（Windows 麦克风 + 系统回放）
echo [capture] 目录：%~dp0
echo [capture] 说明：只安装 Python 依赖，不安装虚拟声卡驱动，不修改系统声音设置。

rem 默认连 150 主部署 8010；采集页面/一键脚本可用 KUNYU_CAPTURE_SERVER 覆盖。
if not defined KUNYU_CAPTURE_SERVER set "KUNYU_CAPTURE_SERVER=https://192.168.41.150:8010"

set "PYTHON="
where py >nul 2>nul && set "PYTHON=py -3"
if not defined PYTHON (
    where python >nul 2>nul && set "PYTHON=python"
)
if not defined PYTHON (
    echo [capture] 未检测到 Python。请先安装 Python 3.9+，安装时勾选 "Add Python to PATH"。
    echo          下载地址：https://www.python.org/downloads/windows/
    pause
    exit /b 2
)

if not exist ".venv\Scripts\python.exe" (
    echo [capture] 未找到 .venv，正在创建虚拟环境...
    %PYTHON% -m venv .venv
    if errorlevel 1 (
        echo [capture] 创建虚拟环境失败。请确认 Python 安装完整，或删除 .venv 后重试。
        pause
        exit /b 2
    )
)

set "VPY=%~dp0.venv\Scripts\python.exe"
"%VPY%" -c "import numpy, soundcard, websockets" >nul 2>nul
if errorlevel 1 (
    echo [capture] 正在安装依赖：numpy soundcard websockets（日志：install.log）
    "%VPY%" -m pip install --upgrade pip > "%~dp0install.log" 2>&1
    "%VPY%" -m pip install numpy soundcard websockets >> "%~dp0install.log" 2>&1
    if errorlevel 1 (
        echo [capture] 依赖安装失败，日志内容如下：
        type "%~dp0install.log"
        echo.
        echo 提示：公司网络若需要代理，请设置 HTTP_PROXY / HTTPS_PROXY 后重试；
        echo       也可运行 诊断.cmd 查看 Python 与环境信息。
        pause
        exit /b 2
    )
)

echo [capture] 启动...
"%VPY%" "%~dp0capture_app.py" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo [capture] 程序退出，代码 %RC%。
    echo 提示：运行 诊断.cmd 可查看 Python 版本、依赖与音频设备；图形界面不可用时会自动切命令行模式。
    pause
)
exit /b %RC%
